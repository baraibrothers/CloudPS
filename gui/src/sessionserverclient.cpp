// SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL

#include <sessionserverclient.h>
#include <settings.h>

#include <QCryptographicHash>
#include <QEventLoop>
#include <QJsonDocument>
#include <QJsonObject>
#include <QNetworkInterface>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QSysInfo>
#include <QTimer>
#include <QUrl>
#include <QLoggingCategory>
#include <QThread>
#include <QCoreApplication>

#include <cstring>
#include <algorithm>

Q_DECLARE_LOGGING_CATEGORY(chiakiGui)
Q_DECLARE_METATYPE(StreamSessionConnectInfo)
// RegisteredHost is already Q_DECLARE_METATYPE'd in host.h

SessionServerClient::SessionServerClient(Settings *settings, QObject *parent)
	: QObject(parent)
	, settings_(settings)
	, nam_(new QNetworkAccessManager(this))
	, tailscale_(new TailscaleController(this))
	, busy_poll_timer_(new QTimer(this))
	, heartbeat_timer_(new QTimer(this))
	, countdown_timer_(new QTimer(this))
{
	qRegisterMetaType<StreamSessionConnectInfo>("StreamSessionConnectInfo");
	base_url_ = settings_->GetSessionServerUrl();
	while(base_url_.endsWith('/'))
		base_url_.chop(1);
	// Device identity + PS5 secrets stay in process memory only (never Chiaki.conf).
	if(settings_->IsManagedSessionMode())
		settings_->EnforceManagedSessionNoPersist();
	device_id_.clear();
	device_token_.clear();
	system_username_.clear();

	busy_poll_timer_->setInterval(5000);
	connect(busy_poll_timer_, &QTimer::timeout, this, &SessionServerClient::onPollBusy);
	heartbeat_timer_->setInterval(15000);
	connect(heartbeat_timer_, &QTimer::timeout, this, &SessionServerClient::onHeartbeat);
	countdown_timer_->setInterval(1000);
	connect(countdown_timer_, &QTimer::timeout, this, &SessionServerClient::onLocalCountdown);
	connect(nam_, &QNetworkAccessManager::finished, this, &SessionServerClient::onReplyFinished);
	connect(tailscale_, &TailscaleController::statusMessage, this, [this](const QString &msg) {
		setState(QStringLiteral("tailscale"), msg);
	});
}

SessionServerClient::~SessionServerClient()
{
	stopEphemeralRegist();
	cleanupLease(false);
}

bool SessionServerClient::configured() const
{
	return !base_url_.isEmpty();
}

void SessionServerClient::setState(const QString &state, const QString &message)
{
	if(state_ != state)
	{
		state_ = state;
		emit stateChanged();
	}
	if(message_ != message)
	{
		message_ = message;
		emit messageChanged();
	}
}

void SessionServerClient::start()
{
	if(!configured())
	{
		emit fatalError(tr("Session server"), tr("No session server URL configured."));
		return;
	}
	// Leave any previous Tailscale identity until the server grants a fresh auth key.
	// (We do NOT call `tailscale up --auth-key=…` here — that only happens after a 200 grant.)
	tailscale_joined_ = false;
	QString ts_err;
	setState(QStringLiteral("tailscale"), tr("Checking Tailscale install (not joining yet)..."));
	if(!tailscale_->ensureReady(&ts_err))
	{
		setState(QStringLiteral("error"), ts_err);
		emit fatalError(tr("Tailscale required"),
			ts_err.isEmpty()
				? tr("Could not install Tailscale. Approve UAC if prompted, then retry.")
				: ts_err);
		return;
	}
	setState(QStringLiteral("starting"),
		tr("Starting CloudPS session…"));
	ensureDeviceRegistered();
}

void SessionServerClient::cancel()
{
	busy_poll_timer_->stop();
	heartbeat_timer_->stop();
	countdown_timer_->stop();
	cleanupLease(true);
	setState(QStringLiteral("cancelled"), tr("Cancelled"));
}

void SessionServerClient::retry()
{
	cancel();
	start();
}

void SessionServerClient::cleanupLease(bool notify_server)
{
	regist_attempt_ = 0;
	stopEphemeralRegist();
	reminder_minutes_sent_.clear();
	heartbeat_timer_->stop();
	busy_poll_timer_->stop();
	countdown_timer_->stop();

	if(notify_server && !lease_id_.isEmpty() && !device_token_.isEmpty() && !base_url_.isEmpty())
	{
		// Pending Accept → abandon (clear Needs attention; banked time stays paused).
		// Active + time left → pause. Time exhausted → end permanently.
		// Must be synchronous: aboutToQuit / force-close exits before async posts finish.
		const bool waitingAccept = (state_ == QStringLiteral("pending"));
		QString path;
		bool keepBanked = false;
		if(waitingAccept)
		{
			path = QStringLiteral("/v1/sessions/%1/abandon").arg(lease_id_);
			keepBanked = seconds_remaining_ > 0;
		}
		else if(seconds_remaining_ > 0)
		{
			path = QStringLiteral("/v1/sessions/%1/pause").arg(lease_id_);
			keepBanked = true;
		}
		else
		{
			path = QStringLiteral("/v1/sessions/%1/end").arg(lease_id_);
		}
		QUrl url(base_url_ + path);
		QNetworkRequest req(url);
		req.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("application/json"));
		req.setRawHeader("X-Device-Token", device_token_.toUtf8());
		req.setTransferTimeout(4000);
		QNetworkReply *reply = nam_->post(req, QByteArrayLiteral("{}"));
		QEventLoop loop;
		QObject::connect(reply, &QNetworkReply::finished, &loop, &QEventLoop::quit);
		QTimer::singleShot(4500, &loop, &QEventLoop::quit);
		loop.exec();
		reply->deleteLater();
		pending_ = Pending::None;
		if(keepBanked)
		{
			// Keep seconds_remaining_ for UI (hr/min/sec) until user reconnects.
			setState(QStringLiteral("paused"),
				tr("Session paused — remaining time saved. Request again when ready."));
		}
	}

	// Always disconnect Tailscale when the lease ends or Chiaki quits — stay offline
	// until the next successful lease grant calls `up` again.
	QString ts_err;
	if(state_ != QStringLiteral("paused"))
		setState(QStringLiteral("tailscale"), tr("Disconnecting Tailscale..."));
	tailscale_->logout(&ts_err);
	tailscale_joined_ = false;

	auth_key_.fill(QChar('0'));
	auth_key_.clear();
	ps5_host_.clear();
	regist_key_.fill('\0');
	regist_key_.clear();
	morning_.fill('\0');
	morning_.clear();
	pin_.clear();
	account_id_.clear();
	need_ephemeral_regist_ = false;
	lease_id_.clear();
	if(busy_)
	{
		busy_ = false;
		emit busyChanged();
	}
}

static QString machineFingerprint()
{
	// Stable per-PC id from physical NIC MACs (hashed — raw MAC never leaves the PC).
	// Do NOT require IsUp: adapter up/down between launches previously changed the hash
	// and made the same PC look new (lost paused-lease continuity / machine_id rebind).
	QStringList macs;
	const auto ifaces = QNetworkInterface::allInterfaces();
	for(const QNetworkInterface &iface : ifaces)
	{
		const auto flags = iface.flags();
		if(flags & QNetworkInterface::IsLoopBack)
			continue;
		const QString hw = iface.hardwareAddress().trimmed().toLower();
		if(hw.isEmpty() || hw == QStringLiteral("00:00:00:00:00:00"))
			continue;
		const QString name = iface.humanReadableName().toLower();
		if(name.contains(QStringLiteral("virtual"))
			|| name.contains(QStringLiteral("vpn"))
			|| name.contains(QStringLiteral("tailscale"))
			|| name.contains(QStringLiteral("hyper-v"))
			|| name.contains(QStringLiteral("vmware"))
			|| name.contains(QStringLiteral("vbox"))
			|| name.contains(QStringLiteral("bluetooth")))
			continue;
		macs.append(hw);
	}
	macs.removeDuplicates();
	std::sort(macs.begin(), macs.end());
	QByteArray material = macs.join(QLatin1Char('|')).toUtf8();
	if(material.isEmpty())
		material = QSysInfo::machineUniqueId();
	if(material.isEmpty())
		material = QSysInfo::machineHostName().toUtf8();
	return QString::fromLatin1(
		QCryptographicHash::hash(material, QCryptographicHash::Sha256).toHex());
}

void SessionServerClient::ensureDeviceRegistered()
{
	if(!device_token_.isEmpty() && !device_id_.isEmpty())
	{
		if(!system_username_.isEmpty())
			emit systemUsernameChanged();
		requestSession();
		return;
	}
	setState(QStringLiteral("registering"), tr("Registering this PC with session server..."));
	pending_ = Pending::Register;
	QJsonObject body;
	body.insert(QStringLiteral("label"), QSysInfo::machineHostName());
	body.insert(QStringLiteral("machine_id"), machineFingerprint());
	postJson(QStringLiteral("/v1/devices/register"),
		QJsonDocument(body).toJson(QJsonDocument::Compact),
		Pending::Register,
		false);
}

void SessionServerClient::requestSession()
{
	setState(QStringLiteral("requesting"), tr("Requesting session…"));
	pending_ = Pending::Request;
	postJson(QStringLiteral("/v1/sessions/request"), QByteArrayLiteral("{}"), Pending::Request, true);
}

void SessionServerClient::postJson(const QString &path, const QByteArray &body, Pending pending, bool with_device_auth)
{
	pending_ = pending;
	QUrl url(base_url_ + path);
	QNetworkRequest req(url);
	req.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("application/json"));
	if(with_device_auth)
		req.setRawHeader("X-Device-Token", device_token_.toUtf8());
	nam_->post(req, body);
}

void SessionServerClient::onReplyFinished(QNetworkReply *reply)
{
	reply->deleteLater();
	const Pending pending = pending_;
	pending_ = Pending::None;

	const int status = reply->attribute(QNetworkRequest::HttpStatusCodeAttribute).toInt();
	const QByteArray raw = reply->readAll();
	QJsonParseError perr{};
	const QJsonDocument doc = QJsonDocument::fromJson(raw, &perr);
	const QJsonObject obj = doc.isObject() ? doc.object() : QJsonObject();

	if(pending == Pending::End || pending == Pending::Pause || pending == Pending::RegistKeys)
		return;

	if(reply->error() != QNetworkReply::NoError && status == 0)
	{
		setState(QStringLiteral("error"), reply->errorString());
		emit fatalError(tr("Session server"), reply->errorString());
		return;
	}

	switch(pending)
	{
		case Pending::Register:
			if(status != 200)
			{
				setState(QStringLiteral("error"), tr("Device registration failed (%1)").arg(status));
				emit fatalError(tr("Session server"), tr("Device registration failed."));
				return;
			}
			handleRegister(obj);
			break;
		case Pending::Request:
			if(status == 409)
			{
				handleBusy(obj);
				return;
			}
			if(status == 202)
			{
				handlePending(obj);
				return;
			}
			if(status == 401 || status == 403)
			{
				// Token invalid/revoked — clear memory and re-register once
				device_id_.clear();
				device_token_.clear();
				system_username_.clear();
				ensureDeviceRegistered();
				return;
			}
			if(status != 200)
			{
				const QString detail = obj.value(QStringLiteral("detail")).toString();
				const QString msg = detail.isEmpty()
					? tr("Could not start a session right now. Please try again later.")
					: detail;
				setState(QStringLiteral("error"), msg);
				emit fatalError(tr("Session"), msg);
				return;
			}
			handleGranted(obj);
			break;
		case Pending::Heartbeat:
		{
			if(status == 409 || status == 404)
			{
				const QString detail = obj.value(QStringLiteral("detail")).toString();
				cleanupLease(false);
				if(detail.contains(QStringLiteral("paused"), Qt::CaseInsensitive))
				{
					setState(QStringLiteral("paused"),
						tr("Session paused — remaining time saved. Request again to continue."));
					emit fatalError(
						tr("Session paused"),
						tr("Your connection dropped. Remaining time was saved — request a session again to continue."));
				}
				else
				{
					setState(QStringLiteral("ended"), tr("Lease ended by server"));
					emit leaseRevoked();
				}
				return;
			}
			if(status == 200)
			{
				ends_at_ = parseServerUtc(obj.value(QStringLiteral("ends_at")).toString());
				seconds_remaining_ = obj.value(QStringLiteral("seconds_remaining")).toInt();
				emit secondsRemainingChanged();
				if(seconds_remaining_ <= 0)
				{
					cleanupLease(true);
					emit leaseExpired();
				}
			}
			break;
		}
		case Pending::Status:
			if(status == 200)
			{
				if(obj.value(QStringLiteral("busy")).toBool())
					handleBusy(obj);
				else
					requestSession();
			}
			break;
		default:
			break;
	}
}

void SessionServerClient::handleRegister(const QJsonObject &obj)
{
	device_id_ = obj.value(QStringLiteral("device_id")).toString();
	device_token_ = obj.value(QStringLiteral("token")).toString();
	system_username_ = obj.value(QStringLiteral("system_username")).toString();
	// Intentionally not written to Settings / Chiaki.conf.
	emit systemUsernameChanged();
	requestSession();
}

void SessionServerClient::handlePending(const QJsonObject &obj)
{
	if(busy_)
	{
		busy_ = false;
		emit busyChanged();
	}
	lease_id_ = obj.value(QStringLiteral("lease_id")).toString();
	system_username_ = obj.value(QStringLiteral("system_username")).toString(system_username_);
	if(!system_username_.isEmpty())
		emit systemUsernameChanged();
	const int banked = obj.value(QStringLiteral("seconds_remaining")).toInt();
	const bool resume = obj.value(QStringLiteral("resume")).toBool(banked > 0);
	if(banked > 0)
	{
		seconds_remaining_ = banked;
		emit secondsRemainingChanged();
	}
	const QString serverMsg = obj.value(QStringLiteral("message")).toString();
	QString msg = serverMsg;
	if(msg.isEmpty())
	{
		msg = resume
			? tr("Resume requested — waiting for admin…")
			: tr("Waiting for approval…");
	}
	setState(QStringLiteral("pending"), msg);
	if(!busy_poll_timer_->isActive())
		busy_poll_timer_->start();
}

void SessionServerClient::handleBusy(const QJsonObject &obj)
{
	busy_ = true;
	emit busyChanged();
	seconds_remaining_ = obj.value(QStringLiteral("seconds_remaining")).toInt();
	const QString holder = obj.value(QStringLiteral("holder_username")).toString();
	ends_at_ = parseServerUtc(obj.value(QStringLiteral("active_lease_ends_at")).toString());
	emit secondsRemainingChanged();
	setState(QStringLiteral("busy"),
		tr("PS5 is busy (%1). Time left: %2s").arg(holder).arg(seconds_remaining_));
	if(!busy_poll_timer_->isActive())
		busy_poll_timer_->start();
	if(!countdown_timer_->isActive())
		countdown_timer_->start();
}

void SessionServerClient::handleGranted(const QJsonObject &obj)
{
	busy_poll_timer_->stop();
	if(busy_)
	{
		busy_ = false;
		emit busyChanged();
	}

	QString err;
	if(!parseGrantPs5(obj, &err))
	{
		setState(QStringLiteral("error"), err);
		emit fatalError(tr("Session server"), err);
		return;
	}

	lease_id_ = obj.value(QStringLiteral("lease_id")).toString();
	system_username_ = obj.value(QStringLiteral("system_username")).toString(system_username_);
	emit systemUsernameChanged();
	ends_at_ = parseServerUtc(obj.value(QStringLiteral("ends_at")).toString());
	heartbeat_interval_sec_ = obj.value(QStringLiteral("heartbeat_interval_sec")).toInt(15);
	seconds_remaining_ = qMax(0, (int)QDateTime::currentDateTimeUtc().secsTo(ends_at_));
	emit secondsRemainingChanged();

	const QJsonObject ts = obj.value(QStringLiteral("tailscale")).toObject();
	auth_key_ = ts.value(QStringLiteral("auth_key")).toString();
	const QString hostname = ts.value(QStringLiteral("hostname")).toString(system_username_);

	if(auth_key_.startsWith(QStringLiteral("tskey-auth-mock-")))
	{
		setState(QStringLiteral("error"),
			tr("Session is not ready yet. Please try again later."));
		cleanupLease(true);
		emit fatalError(tr("Session"),
			tr("Session is not ready yet. Please try again later."));
		return;
	}

	setState(QStringLiteral("tailscale"), tr("Connecting secure network…"));
	QString ts_err;
	if(!tailscale_->up(auth_key_, hostname, &ts_err))
	{
		setState(QStringLiteral("error"), ts_err);
		cleanupLease(true);
		emit fatalError(tr("Tailscale"),
			ts_err.isEmpty()
				? tr("Could not install or join Tailscale. Approve UAC if prompted, then retry.")
				: ts_err);
		return;
	}
	tailscale_joined_ = true;
	auth_key_.fill(QChar('0'));
	auth_key_.clear();

	// Subnet routes (PS5 LAN via Chromebox/haos) are not instant after `tailscale up`.
	QString route_err;
	if(!waitForPs5Route(&route_err))
	{
		setState(QStringLiteral("error"), route_err);
		cleanupLease(true);
		emit fatalError(tr("Network"), route_err);
		return;
	}

	reminder_minutes_sent_.clear();
	heartbeat_timer_->setInterval(qMax(5, heartbeat_interval_sec_) * 1000);
	heartbeat_timer_->start();
	countdown_timer_->start();

	regist_attempt_ = 0;
	if(need_ephemeral_regist_)
	{
		startEphemeralRegist();
		return;
	}
	finishGrantConnect();
}

bool SessionServerClient::waitForPs5Route(QString *error_out)
{
	setState(QStringLiteral("tailscale"),
		tr("Waiting for PS5 network route…"));
	return tailscale_->waitForHostReachable(ps5_host_, kPs5RemotePlayPort, 45000, error_out);
}

bool SessionServerClient::parseGrantPs5(const QJsonObject &obj, QString *error)
{
	const QJsonObject ps5 = obj.value(QStringLiteral("ps5")).toObject();
	ps5_host_ = ps5.value(QStringLiteral("host")).toString();
	nickname_ = ps5.value(QStringLiteral("nickname")).toString();
	target_ = static_cast<ChiakiTarget>(ps5.value(QStringLiteral("target")).toInt(CHIAKI_TARGET_PS5_1));
	pin_ = ps5.value(QStringLiteral("pin")).toString();
	account_id_ = ps5.value(QStringLiteral("account_id")).toString();
	const QString raw_regist = ps5.value(QStringLiteral("regist_key")).toString();
	const QString raw_morning = ps5.value(QStringLiteral("morning")).toString();
	// Managed Accept always sends PIN + Account-ID — prefer fresh ephemeral regist.
	// Reusing stored regist/morning after a prior disconnect fails (0x80108b13).
	const bool have_regist_inputs = !pin_.isEmpty() && !account_id_.isEmpty();
	need_ephemeral_regist_ = have_regist_inputs
		|| raw_regist.isEmpty()
		|| raw_morning.isEmpty();
	regist_key_ = need_ephemeral_regist_ ? QByteArray() : parseRegistKey(raw_regist);
	morning_ = need_ephemeral_regist_ ? QByteArray() : parseMorning(raw_morning);

	if(ps5_host_.isEmpty())
	{
		if(error)
			*error = tr("Server grant missing PS5 Host");
		return false;
	}
	if(need_ephemeral_regist_)
	{
		if(account_id_.isEmpty() || pin_.isEmpty())
		{
			if(error)
				*error = tr("Server grant missing PSN Account-ID / Remote Play PIN for auto-register");
			return false;
		}
		return true;
	}
	if(regist_key_.isEmpty() || morning_.isEmpty())
	{
		if(error)
			*error = tr("Incomplete PS5 configuration from server");
		return false;
	}
	return true;
}

StreamSessionConnectInfo SessionServerClient::makeConnectInfo() const
{
	// Match manual Connect path: honour Settings → Video → Window type
	// (default Fullscreen) so managed CloudPS streams open maximized/fullscreen.
	bool fullscreen = false, zoom = false, stretch = false;
	if(settings_)
	{
		switch(settings_->GetWindowType())
		{
			case WindowType::Fullscreen:
				fullscreen = true;
				break;
			case WindowType::Zoom:
				zoom = true;
				break;
			case WindowType::Stretch:
				stretch = true;
				break;
			default:
				break;
		}
	}
	else
	{
		fullscreen = true;
	}

	return StreamSessionConnectInfo(
		settings_,
		target_,
		ps5_host_,
		nickname_,
		regist_key_,
		morning_,
		pin_,
		QString(),
		false,
		fullscreen,
		zoom,
		stretch);
}

void SessionServerClient::finishGrantConnect()
{
	setState(QStringLiteral("connecting"), tr("Connecting to PS5..."));
	emit sessionReady(makeConnectInfo());
}

void SessionServerClient::startEphemeralRegist()
{
	stopEphemeralRegist();
	++regist_attempt_;
	setState(QStringLiteral("registering"),
		tr("Registering with PS5 (attempt %1/%2)…")
			.arg(regist_attempt_)
			.arg(kMaxRegistAttempts));

	const QByteArray account = QByteArray::fromBase64(account_id_.toUtf8());
	if(account.size() != CHIAKI_PSN_ACCOUNT_ID_SIZE)
	{
		setState(QStringLiteral("error"), tr("Invalid PSN Account-ID from server"));
		cleanupLease(true);
		emit fatalError(tr("PS5 register"),
			tr("PSN Account-ID must be %1 bytes base64 (got invalid value from capture).")
				.arg(CHIAKI_PSN_ACCOUNT_ID_SIZE));
		return;
	}

	regist_host_bytes_ = ps5_host_.toUtf8();
	ChiakiRegistInfo info = {};
	info.host = regist_host_bytes_.constData();
	info.target = target_;
	info.broadcast = false;
	info.pin = (uint32_t)pin_.toULong();
	info.console_pin = 0;
	info.psn_online_id = nullptr;
	info.holepunch_info = nullptr;
	info.rudp = nullptr;
	memcpy(info.psn_account_id, account.constData(), CHIAKI_PSN_ACCOUNT_ID_SIZE);

	chiaki_log_init(&regist_log_, settings_->GetLogLevelMask(), &SessionServerClient::registLogCb, this);
	const ChiakiErrorCode err = chiaki_regist_start(&regist_, &regist_log_, &info, &SessionServerClient::registEventCb, this);
	if(err != CHIAKI_ERR_SUCCESS)
	{
		setState(QStringLiteral("error"), tr("PS5 regist failed to start"));
		cleanupLease(true);
		emit fatalError(tr("PS5 register"), QString::fromLocal8Bit(chiaki_error_string(err)));
		return;
	}
	regist_active_ = true;
}

void SessionServerClient::stopEphemeralRegist()
{
	if(!regist_active_)
		return;
	chiaki_regist_stop(&regist_);
	chiaki_regist_fini(&regist_);
	regist_active_ = false;
}

void SessionServerClient::registLogCb(ChiakiLogLevel level, const char *msg, void *user)
{
	Q_UNUSED(user);
	chiaki_log_cb_print(level, msg, nullptr);
}

void SessionServerClient::registEventCb(ChiakiRegistEvent *event, void *user)
{
	auto *self = static_cast<SessionServerClient *>(user);
	switch(event->type)
	{
		case CHIAKI_REGIST_EVENT_TYPE_FINISHED_SUCCESS:
			QMetaObject::invokeMethod(self,
				std::bind(&SessionServerClient::onEphemeralRegistSuccess, self, RegisteredHost(*event->registered_host)),
				Qt::QueuedConnection);
			break;
		case CHIAKI_REGIST_EVENT_TYPE_FINISHED_FAILED:
		case CHIAKI_REGIST_EVENT_TYPE_FINISHED_CANCELED:
			QMetaObject::invokeMethod(self, &SessionServerClient::onEphemeralRegistFailed, Qt::QueuedConnection);
			break;
		default:
			break;
	}
}

void SessionServerClient::onEphemeralRegistSuccess(const RegisteredHost &host)
{
	if(regist_active_)
	{
		chiaki_regist_fini(&regist_);
		regist_active_ = false;
	}
	regist_attempt_ = 0;
	regist_key_ = host.GetRPRegistKey();
	if(regist_key_.size() < (int)sizeof(ChiakiConnectInfo::regist_key))
		regist_key_ += QByteArray(sizeof(ChiakiConnectInfo::regist_key) - regist_key_.size(), '\0');
	else if(regist_key_.size() > (int)sizeof(ChiakiConnectInfo::regist_key))
		regist_key_ = regist_key_.left(sizeof(ChiakiConnectInfo::regist_key));
	morning_ = host.GetRPKey();
	need_ephemeral_regist_ = false;
	uploadRegistKeysToServer();
	finishGrantConnect();
}

void SessionServerClient::onEphemeralRegistFailed()
{
	if(regist_active_)
	{
		chiaki_regist_fini(&regist_);
		regist_active_ = false;
	}

	if(regist_attempt_ < kMaxRegistAttempts && tailscale_joined_ && !ps5_host_.isEmpty())
	{
		setState(QStringLiteral("registering"),
			tr("PS5 register timed out — waiting for route, then retrying (%1/%2)…")
				.arg(regist_attempt_ + 1)
				.arg(kMaxRegistAttempts));
		QString route_err;
		// Short re-probe; ignore failure and still retry regist once more.
		tailscale_->waitForHostReachable(ps5_host_, kPs5RemotePlayPort, 15000, &route_err);
		QThread::msleep(1500);
		QCoreApplication::processEvents();
		startEphemeralRegist();
		return;
	}

	setState(QStringLiteral("error"), tr("PS5 registration failed"));
	cleanupLease(true);
	emit fatalError(tr("PS5 register"),
		tr("Could not register with the PS5 after several tries. "
		   "Confirm the console is on and Accept again."));
}

void SessionServerClient::uploadRegistKeysToServer()
{
	if(lease_id_.isEmpty() || device_token_.isEmpty())
		return;
	// Persist once on the server so later clients skip ephemeral regist.
	const QByteArray rk = regist_key_;
	size_t rk_len = 0;
	while(rk_len < (size_t)rk.size() && rk.at((int)rk_len) != '\0')
		rk_len++;
	const QString regist_str = QString::fromLatin1(rk.constData(), (int)rk_len);
	const QString morning_b64 = QString::fromLatin1(morning_.toBase64());
	QJsonObject body;
	body.insert(QStringLiteral("regist_key"), regist_str);
	body.insert(QStringLiteral("morning"), morning_b64);
	postJson(QStringLiteral("/v1/sessions/%1/regist-keys").arg(lease_id_),
		QJsonDocument(body).toJson(QJsonDocument::Compact),
		Pending::RegistKeys,
		true);
}

QDateTime SessionServerClient::parseServerUtc(const QString &iso)
{
	QString s = iso.trimmed();
	if(s.isEmpty())
		return {};
	// Pydantic often serializes naive UTC without "Z". Qt then treats it as local time,
	// which makes seconds_remaining=0 in timezones ahead of UTC and immediately ends the lease.
	const bool has_tz = s.endsWith(QLatin1Char('Z'), Qt::CaseInsensitive)
		|| s.contains(QLatin1Char('+'))
		|| s.lastIndexOf(QLatin1Char('-')) > 10;
	if(!has_tz)
		s.append(QLatin1Char('Z'));
	QDateTime dt = QDateTime::fromString(s, Qt::ISODate);
	if(!dt.isValid())
		dt = QDateTime::fromString(s, Qt::ISODateWithMs);
	if(dt.isValid())
		dt = dt.toUTC();
	return dt;
}

QByteArray SessionServerClient::parseRegistKey(const QString &raw)
{
	QByteArray key = raw.toUtf8();
	if(key.size() > (int)sizeof(ChiakiConnectInfo::regist_key))
		key = key.left(sizeof(ChiakiConnectInfo::regist_key));
	if(key.size() < (int)sizeof(ChiakiConnectInfo::regist_key))
		key += QByteArray(sizeof(ChiakiConnectInfo::regist_key) - key.size(), '\0');
	return key;
}

QByteArray SessionServerClient::parseMorning(const QString &raw)
{
	QByteArray morning = QByteArray::fromBase64(raw.toUtf8());
	if(morning.size() == (int)sizeof(ChiakiConnectInfo::morning))
		return morning;
	morning = QByteArray::fromHex(raw.toUtf8());
	if(morning.size() == (int)sizeof(ChiakiConnectInfo::morning))
		return morning;
	morning = raw.toUtf8();
	if(morning.size() == (int)sizeof(ChiakiConnectInfo::morning))
		return morning;
	return {};
}

void SessionServerClient::onPollBusy()
{
	// Pending approval: re-request until admin grants (200) or denies (then 202→new or error).
	if(state_ == QStringLiteral("pending"))
	{
		requestSession();
		return;
	}
	pending_ = Pending::Status;
	QUrl url(base_url_ + QStringLiteral("/v1/sessions/status"));
	QNetworkRequest req(url);
	nam_->get(req);
}

void SessionServerClient::onHeartbeat()
{
	if(lease_id_.isEmpty())
		return;
	pending_ = Pending::Heartbeat;
	postJson(QStringLiteral("/v1/sessions/%1/heartbeat").arg(lease_id_), QByteArrayLiteral("{}"), Pending::Heartbeat, true);
}

void SessionServerClient::onLocalCountdown()
{
	if(seconds_remaining_ > 0)
	{
		seconds_remaining_--;
		emit secondsRemainingChanged();
	}
	if(!lease_id_.isEmpty() && !busy_ && seconds_remaining_ > 0)
	{
		static const int kRemindMinutes[] = {10, 5, 2, 1};
		for(int mins : kRemindMinutes)
		{
			const int threshold = mins * 60;
			if(seconds_remaining_ == threshold && !reminder_minutes_sent_.contains(mins))
			{
				reminder_minutes_sent_.insert(mins);
				emit timeReminder(mins);
			}
		}
	}
	// Only expire after we have an active countdown from a positive remaining time.
	// (Mis-parsed ends_at as local used to yield 0 immediately and kill the lease.)
	if(!lease_id_.isEmpty() && seconds_remaining_ <= 0 && !busy_
		&& (state_ == QStringLiteral("connecting")
			|| state_ == QStringLiteral("streaming")
			|| state_ == QStringLiteral("granted")
			|| heartbeat_timer_->isActive()))
	{
		cleanupLease(true);
		emit leaseExpired();
	}
	else if(busy_ && seconds_remaining_ <= 0)
	{
		// Time elapsed locally — re-check status
		onPollBusy();
	}
	if(busy_)
	{
		setState(QStringLiteral("busy"),
			tr("PS5 is busy. Time left: %1s").arg(seconds_remaining_));
	}
}

// SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL

#include <sessionserverclient.h>
#include <settings.h>

#include <QJsonDocument>
#include <QJsonObject>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QUrl>
#include <QLoggingCategory>

Q_DECLARE_LOGGING_CATEGORY(chiakiGui)
Q_DECLARE_METATYPE(StreamSessionConnectInfo)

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
	// Drop any previous Tailscale identity — stay disconnected until this lease is granted.
	setState(QStringLiteral("tailscale"), tr("Disconnecting previous Tailscale session..."));
	QString ts_err;
	tailscale_->logout(&ts_err);
	tailscale_joined_ = false;

	// Install/start Tailscale service (not logged in) so grant → up is fast.
	setState(QStringLiteral("tailscale"), tr("Checking Tailscale..."));
	if(!tailscale_->ensureReady(&ts_err))
	{
		setState(QStringLiteral("error"), ts_err);
		emit fatalError(tr("Tailscale required"),
			ts_err.isEmpty()
				? tr("Could not install Tailscale. Approve UAC if prompted, then retry.")
				: ts_err);
		return;
	}
	setState(QStringLiteral("starting"), tr("Contacting session server..."));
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
	reminder_minutes_sent_.clear();
	heartbeat_timer_->stop();
	busy_poll_timer_->stop();
	countdown_timer_->stop();

	if(notify_server && !lease_id_.isEmpty() && !device_token_.isEmpty() && !base_url_.isEmpty())
	{
		pending_ = Pending::End;
		postJson(QStringLiteral("/v1/sessions/%1/end").arg(lease_id_), QByteArrayLiteral("{}"), Pending::End, true);
	}

	// Always disconnect Tailscale when the lease ends or Chiaki quits — stay offline
	// until the next successful lease grant calls `up` again.
	QString ts_err;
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
	lease_id_.clear();
	if(busy_)
	{
		busy_ = false;
		emit busyChanged();
	}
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
	postJson(QStringLiteral("/v1/devices/register"),
		QByteArrayLiteral("{\"label\":\"chiaki-pc\"}"),
		Pending::Register,
		false);
}

void SessionServerClient::requestSession()
{
	setState(QStringLiteral("requesting"), tr("Requesting PS5 session..."));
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

	if(pending == Pending::End)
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
				const QString detail = obj.value(QStringLiteral("detail")).toString(tr("Session request failed (%1)").arg(status));
				setState(QStringLiteral("error"), detail);
				emit fatalError(tr("Session server"), detail);
				return;
			}
			handleGranted(obj);
			break;
		case Pending::Heartbeat:
		{
			if(status == 409 || status == 404)
			{
				setState(QStringLiteral("ended"), tr("Lease ended by server"));
				cleanupLease(false);
				emit leaseRevoked();
				return;
			}
			if(status == 200)
			{
				ends_at_ = QDateTime::fromString(obj.value(QStringLiteral("ends_at")).toString(), Qt::ISODate);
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

void SessionServerClient::handleBusy(const QJsonObject &obj)
{
	busy_ = true;
	emit busyChanged();
	seconds_remaining_ = obj.value(QStringLiteral("seconds_remaining")).toInt();
	const QString holder = obj.value(QStringLiteral("holder_username")).toString();
	ends_at_ = QDateTime::fromString(obj.value(QStringLiteral("active_lease_ends_at")).toString(), Qt::ISODate);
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
	StreamSessionConnectInfo info;
	if(!buildConnectInfo(obj, &info, &err))
	{
		setState(QStringLiteral("error"), err);
		emit fatalError(tr("Session server"), err);
		return;
	}

	lease_id_ = obj.value(QStringLiteral("lease_id")).toString();
	system_username_ = obj.value(QStringLiteral("system_username")).toString(system_username_);
	emit systemUsernameChanged();
	ends_at_ = QDateTime::fromString(obj.value(QStringLiteral("ends_at")).toString(), Qt::ISODate);
	heartbeat_interval_sec_ = obj.value(QStringLiteral("heartbeat_interval_sec")).toInt(15);
	seconds_remaining_ = qMax(0, (int)QDateTime::currentDateTimeUtc().secsTo(ends_at_.toUTC()));
	emit secondsRemainingChanged();

	const QJsonObject ts = obj.value(QStringLiteral("tailscale")).toObject();
	auth_key_ = ts.value(QStringLiteral("auth_key")).toString();
	const QString hostname = ts.value(QStringLiteral("hostname")).toString(system_username_);

	// Install/start Tailscale if needed, then join with server-issued ephemeral auth key.
	setState(QStringLiteral("tailscale"), tr("Preparing Tailscale..."));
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

	// Drop auth key from memory after successful up
	auth_key_.fill(QChar('0'));
	auth_key_.clear();

	reminder_minutes_sent_.clear();
	heartbeat_timer_->setInterval(qMax(5, heartbeat_interval_sec_) * 1000);
	heartbeat_timer_->start();
	countdown_timer_->start();
	setState(QStringLiteral("connecting"), tr("Connecting to PS5..."));
	emit sessionReady(info);
}

bool SessionServerClient::buildConnectInfo(const QJsonObject &obj, StreamSessionConnectInfo *out, QString *error)
{
	const QJsonObject ps5 = obj.value(QStringLiteral("ps5")).toObject();
	ps5_host_ = ps5.value(QStringLiteral("host")).toString();
	nickname_ = ps5.value(QStringLiteral("nickname")).toString();
	target_ = static_cast<ChiakiTarget>(ps5.value(QStringLiteral("target")).toInt(CHIAKI_TARGET_PS5_1));
	pin_ = ps5.value(QStringLiteral("pin")).toString();
	regist_key_ = parseRegistKey(ps5.value(QStringLiteral("regist_key")).toString());
	morning_ = parseMorning(ps5.value(QStringLiteral("morning")).toString());

	if(ps5_host_.isEmpty() || regist_key_.isEmpty() || morning_.isEmpty())
	{
		if(error)
			*error = tr("Incomplete PS5 configuration from server");
		return false;
	}

	*out = StreamSessionConnectInfo(
		settings_,
		target_,
		ps5_host_,
		nickname_,
		regist_key_,
		morning_,
		pin_,
		QString(),
		false,
		false,
		false,
		false);
	return true;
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
	if(!lease_id_.isEmpty() && seconds_remaining_ <= 0)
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

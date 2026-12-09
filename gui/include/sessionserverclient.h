// SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL

#ifndef CHIAKI_SESSIONSERVERCLIENT_H
#define CHIAKI_SESSIONSERVERCLIENT_H

#include "streamsession.h"
#include "tailscalecontroller.h"
#include "host.h"

#include <chiaki/regist.h>
#include <chiaki/log.h>

#include <QObject>
#include <QNetworkAccessManager>
#include <QTimer>
#include <QJsonObject>
#include <QDateTime>
#include <QSet>

class Settings;

class SessionServerClient : public QObject
{
	Q_OBJECT
	Q_PROPERTY(QString state READ state NOTIFY stateChanged)
	Q_PROPERTY(QString message READ message NOTIFY messageChanged)
	Q_PROPERTY(QString systemUsername READ systemUsername NOTIFY systemUsernameChanged)
	Q_PROPERTY(int secondsRemaining READ secondsRemaining NOTIFY secondsRemainingChanged)
	Q_PROPERTY(bool busy READ busy NOTIFY busyChanged)
	Q_PROPERTY(bool configured READ configured CONSTANT)

public:
	explicit SessionServerClient(Settings *settings, QObject *parent = nullptr);
	~SessionServerClient() override;

	bool configured() const;
	QString state() const { return state_; }
	QString message() const { return message_; }
	QString systemUsername() const { return system_username_; }
	int secondsRemaining() const { return seconds_remaining_; }
	bool busy() const { return busy_; }
	QString leaseId() const { return lease_id_; }

	Q_INVOKABLE void start();
	Q_INVOKABLE void cancel();
	Q_INVOKABLE void retry();

	/** Wipe in-memory secrets; logout Tailscale; notify server if possible. */
	void cleanupLease(bool notify_server);

signals:
	void stateChanged();
	void messageChanged();
	void systemUsernameChanged();
	void secondsRemainingChanged();
	void busyChanged();
	void sessionReady(const StreamSessionConnectInfo &info);
	void leaseExpired();
	void leaseRevoked();
	/** Fired once when remaining time crosses 10 / 5 / 2 / 1 minutes. */
	void timeReminder(int minutesLeft);
	void fatalError(const QString &title, const QString &text);

private slots:
	void onReplyFinished(QNetworkReply *reply);
	void onPollBusy();
	void onHeartbeat();
	void onLocalCountdown();
	void onEphemeralRegistSuccess(const RegisteredHost &host);
	void onEphemeralRegistFailed();

private:
	enum class Pending {
		None,
		Register,
		Request,
		Heartbeat,
		End,
		Pause,
		Status,
		RegistKeys,
	};

	void setState(const QString &state, const QString &message = QString());
	void ensureDeviceRegistered();
	void requestSession();
	void postJson(const QString &path, const QByteArray &body, Pending pending, bool with_device_auth);
	void handleRegister(const QJsonObject &obj);
	void handleGranted(const QJsonObject &obj);
	void handlePending(const QJsonObject &obj);
	void handleBusy(const QJsonObject &obj);
	bool parseGrantPs5(const QJsonObject &obj, QString *error);
	StreamSessionConnectInfo makeConnectInfo() const;
	void finishGrantConnect();
	bool waitForPs5Route(QString *error_out = nullptr);
	void startEphemeralRegist();
	void stopEphemeralRegist();
	void uploadRegistKeysToServer();
	static QByteArray parseRegistKey(const QString &raw);
	static QByteArray parseMorning(const QString &raw);
	/** Server datetimes are UTC; JSON often omits trailing Z — treat naive ISO as UTC. */
	static QDateTime parseServerUtc(const QString &iso);
	static void registLogCb(ChiakiLogLevel level, const char *msg, void *user);
	static void registEventCb(ChiakiRegistEvent *event, void *user);

	Settings *settings_ = nullptr;
	QNetworkAccessManager *nam_ = nullptr;
	TailscaleController *tailscale_ = nullptr;
	QTimer *busy_poll_timer_ = nullptr;
	QTimer *heartbeat_timer_ = nullptr;
	QTimer *countdown_timer_ = nullptr;

	QString base_url_;
	QString device_id_;
	QString device_token_;
	QString system_username_;
	QString lease_id_;
	QDateTime ends_at_;
	int seconds_remaining_ = 0;
	int heartbeat_interval_sec_ = 15;
	bool busy_ = false;
	QString state_ = QStringLiteral("idle");
	QString message_;
	Pending pending_ = Pending::None;

	// Ephemeral secrets — never written to Settings/QSettings
	QString auth_key_;
	QString ps5_host_;
	QByteArray regist_key_;
	QByteArray morning_;
	QString pin_;
	QString account_id_;
	ChiakiTarget target_ = CHIAKI_TARGET_PS5_1;
	QString nickname_;
	QSet<int> reminder_minutes_sent_;
	/** True after a successful `tailscale up` with a lease auth key. */
	bool tailscale_joined_ = false;
	bool need_ephemeral_regist_ = false;
	/** Ephemeral regist attempts after Tailscale join (route may need settle time). */
	int regist_attempt_ = 0;
	static constexpr int kMaxRegistAttempts = 3;
	/** PS5 Remote Play control port — used as Tailscale subnet readiness probe. */
	static constexpr quint16 kPs5RemotePlayPort = 9295;

	// Chiaki regist (in-memory only; keeps host QByteArray alive for C API)
	bool regist_active_ = false;
	QByteArray regist_host_bytes_;
	ChiakiLog regist_log_{};
	ChiakiRegist regist_{};
};

#endif // CHIAKI_SESSIONSERVERCLIENT_H

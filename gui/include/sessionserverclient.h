// SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL

#ifndef CHIAKI_SESSIONSERVERCLIENT_H
#define CHIAKI_SESSIONSERVERCLIENT_H

#include "streamsession.h"
#include "tailscalecontroller.h"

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

private:
	enum class Pending {
		None,
		Register,
		Request,
		Heartbeat,
		End,
		Status,
	};

	void setState(const QString &state, const QString &message = QString());
	void ensureDeviceRegistered();
	void requestSession();
	void postJson(const QString &path, const QByteArray &body, Pending pending, bool with_device_auth);
	void handleRegister(const QJsonObject &obj);
	void handleGranted(const QJsonObject &obj);
	void handleBusy(const QJsonObject &obj);
	bool buildConnectInfo(const QJsonObject &obj, StreamSessionConnectInfo *out, QString *error);
	static QByteArray parseRegistKey(const QString &raw);
	static QByteArray parseMorning(const QString &raw);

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
	ChiakiTarget target_ = CHIAKI_TARGET_PS5_1;
	QString nickname_;
	QSet<int> reminder_minutes_sent_;
	/** True after a successful `tailscale up` with a lease auth key. */
	bool tailscale_joined_ = false;
};

#endif // CHIAKI_SESSIONSERVERCLIENT_H

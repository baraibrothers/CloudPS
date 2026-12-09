// SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL

#ifndef CHIAKI_TAILSCALECONTROLLER_H
#define CHIAKI_TAILSCALECONTROLLER_H

#include <QObject>
#include <QString>

class TailscaleController : public QObject
{
	Q_OBJECT

public:
	explicit TailscaleController(QObject *parent = nullptr);

	bool isAvailable() const;
	QString binaryPath() const;

	/**
	 * Ensure Tailscale CLI is present and the service is running.
	 * On Windows, downloads + silent-installs Tailscale if missing (may prompt UAC).
	 */
	bool ensureReady(QString *error_out = nullptr);

	/** Bring up Tailscale with an ephemeral auth key. Secrets are not logged. */
	bool up(const QString &auth_key, const QString &hostname, QString *error_out = nullptr);

	/**
	 * After `up()`, wait until host:port accepts TCP (subnet route ready).
	 * PS5 Remote Play control is typically TCP 9295.
	 */
	bool waitForHostReachable(const QString &host, quint16 port, int timeout_ms = 45000,
		QString *error_out = nullptr);

	/** Logout / disconnect the current Tailscale identity used for the lease. */
	bool logout(QString *error_out = nullptr);

signals:
	void statusMessage(const QString &message);

private:
	QString findBinary() const;
	void clearCache();
	bool run(const QStringList &args, QString *stdout_out, QString *error_out, int timeout_ms = 60000) const;
	bool ensureServiceStarted(QString *error_out);
#ifdef Q_OS_WIN
	bool installWindows(QString *error_out);
	bool downloadFile(const QString &url, const QString &dest, QString *error_out);
	bool runElevated(const QString &program, const QStringList &args, QString *error_out, int timeout_ms = 600000);
#endif

	mutable QString cached_path;
};

#endif // CHIAKI_TAILSCALECONTROLLER_H

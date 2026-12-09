// SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL

#include <tailscalecontroller.h>

#include <QFile>
#include <QFileInfo>
#include <QProcess>
#include <QStandardPaths>
#include <QThread>
#include <QCoreApplication>
#include <QDateTime>
#include <QTcpSocket>

#ifdef Q_OS_WIN
#include <QDir>
#include <QTemporaryDir>
#endif

TailscaleController::TailscaleController(QObject *parent) : QObject(parent)
{
}

void TailscaleController::clearCache()
{
	cached_path.clear();
}

QString TailscaleController::findBinary() const
{
	if(!cached_path.isEmpty())
		return cached_path;

	QString found = QStandardPaths::findExecutable(QStringLiteral("tailscale"));
#ifdef Q_OS_WIN
	if(found.isEmpty())
	{
		const QStringList candidates = {
			QStringLiteral("C:/Program Files/Tailscale/tailscale.exe"),
			QStringLiteral("C:/Program Files (x86)/Tailscale/tailscale.exe"),
			QDir::homePath() + QStringLiteral("/AppData/Local/Tailscale/tailscale.exe"),
		};
		for(const QString &path : candidates)
		{
			if(QFileInfo::exists(path))
			{
				found = path;
				break;
			}
		}
	}
#elif defined(Q_OS_MACOS)
	if(found.isEmpty())
	{
		const QStringList candidates = {
			QStringLiteral("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
			QStringLiteral("/usr/local/bin/tailscale"),
			QStringLiteral("/opt/homebrew/bin/tailscale"),
		};
		for(const QString &path : candidates)
		{
			if(QFileInfo::exists(path))
			{
				found = path;
				break;
			}
		}
	}
#endif
	cached_path = found;
	return cached_path;
}

bool TailscaleController::isAvailable() const
{
	return !findBinary().isEmpty();
}

QString TailscaleController::binaryPath() const
{
	return findBinary();
}

bool TailscaleController::run(const QStringList &args, QString *stdout_out, QString *error_out, int timeout_ms) const
{
	const QString bin = findBinary();
	if(bin.isEmpty())
	{
		if(error_out)
			*error_out = QStringLiteral("Tailscale CLI not found. Install Tailscale and retry.");
		return false;
	}

	QProcess proc;
	proc.setProgram(bin);
	proc.setArguments(args);
	proc.start();
	if(!proc.waitForStarted(5000))
	{
		if(error_out)
			*error_out = QStringLiteral("Failed to start Tailscale CLI");
		return false;
	}
	if(!proc.waitForFinished(timeout_ms))
	{
		proc.kill();
		if(error_out)
			*error_out = QStringLiteral("Tailscale CLI timed out");
		return false;
	}
	if(stdout_out)
		*stdout_out = QString::fromUtf8(proc.readAllStandardOutput());
	const QString err = QString::fromUtf8(proc.readAllStandardError()).trimmed();
	if(proc.exitStatus() != QProcess::NormalExit || proc.exitCode() != 0)
	{
		if(error_out)
			*error_out = err.isEmpty() ? QStringLiteral("Tailscale command failed (exit %1)").arg(proc.exitCode()) : err;
		return false;
	}
	return true;
}

bool TailscaleController::ensureServiceStarted(QString *error_out)
{
#ifdef Q_OS_WIN
	emit statusMessage(tr("Starting Tailscale service..."));
	QProcess svc;
	svc.start(QStringLiteral("sc.exe"), {QStringLiteral("query"), QStringLiteral("Tailscale")});
	svc.waitForFinished(10000);
	const QString out = QString::fromUtf8(svc.readAllStandardOutput());
	if(out.contains(QStringLiteral("RUNNING")))
		return true;

	QProcess start;
	start.start(QStringLiteral("sc.exe"), {QStringLiteral("start"), QStringLiteral("Tailscale")});
	start.waitForFinished(30000);
	// Also try net start
	if(start.exitCode() != 0)
	{
		QProcess net;
		net.start(QStringLiteral("net.exe"), {QStringLiteral("start"), QStringLiteral("Tailscale")});
		net.waitForFinished(30000);
	}
	QThread::msleep(1500);
	Q_UNUSED(error_out);
	return isAvailable();
#else
	Q_UNUSED(error_out);
	return true;
#endif
}

#ifdef Q_OS_WIN
bool TailscaleController::downloadFile(const QString &url, const QString &dest, QString *error_out)
{
	emit statusMessage(tr("Downloading Tailscale installer..."));
	QProcess curl;
	curl.setProgram(QStringLiteral("curl.exe"));
	curl.setArguments({
		QStringLiteral("-L"),
		QStringLiteral("--fail"),
		QStringLiteral("--retry"), QStringLiteral("3"),
		QStringLiteral("-o"), dest,
		url
	});
	curl.start();
	if(!curl.waitForStarted(5000))
	{
		// Fallback: powershell
		QProcess ps;
		ps.setProgram(QStringLiteral("powershell.exe"));
		ps.setArguments({
			QStringLiteral("-NoProfile"),
			QStringLiteral("-ExecutionPolicy"), QStringLiteral("Bypass"),
			QStringLiteral("-Command"),
			QStringLiteral("Invoke-WebRequest -UseBasicParsing -Uri '%1' -OutFile '%2'").arg(url, dest)
		});
		ps.start();
		if(!ps.waitForStarted(5000))
		{
			if(error_out)
				*error_out = QStringLiteral("Could not start download (curl/powershell missing)");
			return false;
		}
		if(!ps.waitForFinished(600000) || ps.exitCode() != 0)
		{
			if(error_out)
				*error_out = QStringLiteral("Tailscale download failed");
			return false;
		}
		return QFileInfo::exists(dest) && QFileInfo(dest).size() > 1024 * 1024;
	}
	if(!curl.waitForFinished(600000) || curl.exitCode() != 0)
	{
		if(error_out)
			*error_out = QStringLiteral("Tailscale download failed (curl exit %1)").arg(curl.exitCode());
		return false;
	}
	return QFileInfo::exists(dest) && QFileInfo(dest).size() > 1024 * 1024;
}

bool TailscaleController::runElevated(const QString &program, const QStringList &args, QString *error_out, int timeout_ms)
{
	// PowerShell Start-Process -Verb RunAs elevates (UAC) and can wait.
	QString argList;
	for(const QString &a : args)
	{
		QString e = a;
		e.replace(QLatin1Char('\''), QStringLiteral("''"));
		if(!argList.isEmpty())
			argList += QLatin1Char(',');
		argList += QStringLiteral("'%1'").arg(e);
	}
	QString prog = program;
	prog.replace(QLatin1Char('\''), QStringLiteral("''"));
	const QString cmd = QStringLiteral(
		"$p = Start-Process -FilePath '%1' -ArgumentList @(%2) -Verb RunAs -Wait -PassThru; exit $p.ExitCode"
	).arg(prog, argList);

	QProcess ps;
	ps.setProgram(QStringLiteral("powershell.exe"));
	ps.setArguments({
		QStringLiteral("-NoProfile"),
		QStringLiteral("-ExecutionPolicy"), QStringLiteral("Bypass"),
		QStringLiteral("-Command"), cmd
	});
	ps.start();
	if(!ps.waitForStarted(10000))
	{
		if(error_out)
			*error_out = QStringLiteral("Failed to start elevated installer");
		return false;
	}
	if(!ps.waitForFinished(timeout_ms))
	{
		ps.kill();
		if(error_out)
			*error_out = QStringLiteral("Elevated installer timed out");
		return false;
	}
	if(ps.exitCode() != 0)
	{
		if(error_out)
			*error_out = QStringLiteral("Installer failed (exit %1). Approve UAC if prompted.").arg(ps.exitCode());
		return false;
	}
	return true;
}

bool TailscaleController::installWindows(QString *error_out)
{
	emit statusMessage(tr("Tailscale not found — installing..."));

	// Prefer winget when available (no separate download)
	QString winget = QStandardPaths::findExecutable(QStringLiteral("winget"));
	if(winget.isEmpty() && QFileInfo::exists(QStringLiteral("C:/Program Files/WindowsApps")))
	{
		// common stub path
		const QString guess = QStringLiteral("C:/Users/") + qEnvironmentVariable("USERNAME")
			+ QStringLiteral("/AppData/Local/Microsoft/WindowsApps/winget.exe");
		if(QFileInfo::exists(guess))
			winget = guess;
	}
	if(!winget.isEmpty())
	{
		emit statusMessage(tr("Installing Tailscale via winget (approve UAC if asked)..."));
		const QStringList wargs = {
			QStringLiteral("install"),
			QStringLiteral("-e"),
			QStringLiteral("--id"), QStringLiteral("Tailscale.Tailscale"),
			QStringLiteral("--accept-package-agreements"),
			QStringLiteral("--accept-source-agreements"),
			QStringLiteral("--disable-interactivity"),
		};
		if(runElevated(winget, wargs, error_out, 600000))
		{
			clearCache();
			for(int i = 0; i < 60; ++i)
			{
				QThread::msleep(1000);
				QCoreApplication::processEvents();
				clearCache();
				if(isAvailable())
				{
					ensureServiceStarted(error_out);
					return true;
				}
			}
		}
		// Fall through to MSI if winget path failed
	}

	QTemporaryDir tmp;
	if(!tmp.isValid())
	{
		if(error_out)
			*error_out = QStringLiteral("Could not create temp dir for Tailscale installer");
		return false;
	}
	const QString msi = tmp.path() + QStringLiteral("/tailscale-setup.msi");
	const QString url = QStringLiteral("https://pkgs.tailscale.com/stable/tailscale-setup-latest-amd64.msi");
	if(!downloadFile(url, msi, error_out))
		return false;

	emit statusMessage(tr("Installing Tailscale (approve UAC if asked)..."));
	const QStringList msiexecArgs = {
		QStringLiteral("/i"), msi,
		QStringLiteral("/qn"),
		QStringLiteral("/norestart"),
		QStringLiteral("ALLUSERS=1"),
	};
	if(!runElevated(QStringLiteral("msiexec.exe"), msiexecArgs, error_out, 600000))
		return false;

	clearCache();
	for(int i = 0; i < 90; ++i)
	{
		QThread::msleep(1000);
		QCoreApplication::processEvents();
		clearCache();
		if(isAvailable())
		{
			ensureServiceStarted(error_out);
			emit statusMessage(tr("Tailscale installed."));
			return true;
		}
	}
	if(error_out)
		*error_out = QStringLiteral("Tailscale installed but CLI not found yet. Reboot and retry.");
	return false;
}
#endif

bool TailscaleController::ensureReady(QString *error_out)
{
	clearCache();
	if(isAvailable())
	{
		ensureServiceStarted(error_out);
		clearCache();
		if(isAvailable())
			return true;
	}

#ifdef Q_OS_WIN
	return installWindows(error_out);
#elif defined(Q_OS_LINUX)
	if(error_out)
		*error_out = QStringLiteral(
			"Tailscale is not installed. On Linux install with: curl -fsSL https://tailscale.com/install.sh | sh");
	return false;
#elif defined(Q_OS_MACOS)
	if(error_out)
		*error_out = QStringLiteral(
			"Tailscale is not installed. Install Tailscale from the Mac App Store or https://tailscale.com/download");
	return false;
#else
	if(error_out)
		*error_out = QStringLiteral("Tailscale is not installed on this platform.");
	return false;
#endif
}

bool TailscaleController::up(const QString &auth_key, const QString &hostname, QString *error_out)
{
	if(auth_key.isEmpty())
	{
		if(error_out)
			*error_out = QStringLiteral("Missing Tailscale auth key");
		return false;
	}
	if(auth_key.startsWith(QStringLiteral("tskey-auth-mock-")))
	{
		if(error_out)
			*error_out = QStringLiteral(
				"Received a mock Tailscale auth key. Paste a real tskey-auth-… key on the session-server dashboard.");
		return false;
	}
	if(!ensureReady(error_out))
		return false;

	emit statusMessage(tr("Joining Tailscale with session auth key..."));
	QStringList args;
	args << QStringLiteral("up")
		 << QStringLiteral("--auth-key=%1").arg(auth_key)
		 << QStringLiteral("--reset")
		 << QStringLiteral("--force-reauth")
		 << QStringLiteral("--accept-routes")
		 << QStringLiteral("--accept-dns=false");
	if(!hostname.isEmpty())
		args << QStringLiteral("--hostname=%1").arg(hostname);
	QString unused;
	QString run_err;
	if(run(args, &unused, &run_err, 180000))
		return true;

#ifdef Q_OS_WIN
	// Auth-key login sometimes needs elevation after logout / first install.
	emit statusMessage(tr("Retrying Tailscale join elevated (approve UAC if asked)..."));
	QString elev_err;
	const QString bin = findBinary();
	if(!bin.isEmpty() && runElevated(bin, args, &elev_err, 180000))
		return true;
	if(error_out)
		*error_out = elev_err.isEmpty() ? run_err : elev_err;
	return false;
#else
	if(error_out)
		*error_out = run_err;
	return false;
#endif
}

bool TailscaleController::waitForHostReachable(const QString &host, quint16 port, int timeout_ms,
	QString *error_out)
{
	if(host.isEmpty() || port == 0)
	{
		if(error_out)
			*error_out = QStringLiteral("Missing host/port for reachability wait");
		return false;
	}

	const qint64 deadline = QDateTime::currentMSecsSinceEpoch() + qMax(1000, timeout_ms);
	int attempt = 0;
	while(QDateTime::currentMSecsSinceEpoch() < deadline)
	{
		++attempt;
		emit statusMessage(tr("Waiting for console route (%1:%2)… attempt %3")
			.arg(host)
			.arg(port)
			.arg(attempt));

		QTcpSocket sock;
		sock.connectToHost(host, port);
		if(sock.waitForConnected(2500))
		{
			sock.disconnectFromHost();
			if(sock.state() != QAbstractSocket::UnconnectedState)
				sock.waitForDisconnected(1000);
			emit statusMessage(tr("Console reachable at %1:%2").arg(host).arg(port));
			return true;
		}

		QThread::msleep(1000);
		QCoreApplication::processEvents();
	}

	if(error_out)
	{
		*error_out = tr("Console %1:%2 not reachable over Tailscale within %3s. "
			"Check subnet routes, then Accept again.")
			.arg(host)
			.arg(port)
			.arg(qMax(1, timeout_ms / 1000));
	}
	return false;
}

bool TailscaleController::logout(QString *error_out)
{
	if(!isAvailable())
		return true;
	emit statusMessage(tr("Disconnecting Tailscale (lease ended / app quit)..."));
	QString unused;
	QString logout_err;
	// Always logout then down so the node leaves the tailnet until the next lease grant.
	const bool logged_out = run({QStringLiteral("logout")}, &unused, &logout_err, 60000);
	QString down_err;
	const bool downed = run({QStringLiteral("down")}, &unused, &down_err, 30000);
	if(logged_out || downed)
		return true;
	if(error_out)
		*error_out = down_err.isEmpty() ? logout_err : down_err;
	return false;
}

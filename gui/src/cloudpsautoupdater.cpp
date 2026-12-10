#include <cloudpsautoupdater.h>

#include <QCoreApplication>
#include <QCryptographicHash>
#include <QDir>
#include <QDirIterator>
#include <QEventLoop>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMessageBox>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QProcess>
#include <QProgressDialog>
#include <QStandardPaths>
#include <QTimer>
#include <QUrl>
#include <QVersionNumber>

#if defined(Q_OS_WIN)
#include <windows.h>
#endif

namespace {

constexpr auto kConfigUrl =
	"https://raw.githubusercontent.com/baraibrothers/Button-config/main/ps5cloud.json";
constexpr auto kManifestUrl =
	"https://cloudps5.knightflix.in/download/update-manifest.json";
constexpr auto kFallbackSessionUrl = "https://cloudps5.knightflix.in";

static QByteArray httpGet(const QUrl &url, int timeoutMs, QString *errorOut)
{
	QNetworkAccessManager nam;
	QNetworkRequest req(url);
	req.setAttribute(QNetworkRequest::RedirectPolicyAttribute, QNetworkRequest::NoLessSafeRedirectPolicy);
	req.setTransferTimeout(timeoutMs);
	QNetworkReply *reply = nam.get(req);
	QEventLoop loop;
	QObject::connect(reply, &QNetworkReply::finished, &loop, &QEventLoop::quit);
	QTimer::singleShot(timeoutMs + 2000, &loop, &QEventLoop::quit);
	loop.exec();
	if(!reply->isFinished())
	{
		reply->abort();
		if(errorOut)
			*errorOut = QStringLiteral("timeout fetching %1").arg(url.toString());
		reply->deleteLater();
		return {};
	}
	if(reply->error() != QNetworkReply::NoError)
	{
		if(errorOut)
			*errorOut = reply->errorString();
		reply->deleteLater();
		return {};
	}
	const QByteArray body = reply->readAll();
	reply->deleteLater();
	return body;
}

static bool httpDownloadToFile(const QUrl &url, const QString &path, QProgressDialog *progress, QString *errorOut)
{
	QFile::remove(path);
	QFile out(path);
	if(!out.open(QIODevice::WriteOnly))
	{
		if(errorOut)
			*errorOut = QStringLiteral("cannot write %1").arg(path);
		return false;
	}

	QNetworkAccessManager nam;
	QNetworkRequest req(url);
	req.setAttribute(QNetworkRequest::RedirectPolicyAttribute, QNetworkRequest::NoLessSafeRedirectPolicy);
	req.setTransferTimeout(15 * 60 * 1000);
	QNetworkReply *reply = nam.get(req);

	QObject::connect(reply, &QNetworkReply::readyRead, [&]() {
		out.write(reply->readAll());
	});
	QObject::connect(reply, &QNetworkReply::downloadProgress, [&](qint64 rec, qint64 total) {
		if(!progress || total <= 0)
			return;
		progress->setMaximum(1000);
		progress->setValue(static_cast<int>((rec * 1000) / total));
		progress->setLabelText(
			QCoreApplication::translate("CloudPsAutoUpdater", "Downloading update… %1 / %2 MB")
				.arg(rec / (1024.0 * 1024.0), 0, 'f', 1)
				.arg(total / (1024.0 * 1024.0), 0, 'f', 1));
		QCoreApplication::processEvents();
	});

	QEventLoop loop;
	QObject::connect(reply, &QNetworkReply::finished, &loop, &QEventLoop::quit);
	if(progress)
	{
		QObject::connect(progress, &QProgressDialog::canceled, reply, &QNetworkReply::abort);
	}
	loop.exec();

	out.write(reply->readAll());
	out.close();

	const bool ok = reply->error() == QNetworkReply::NoError && QFileInfo(path).size() > 1024 * 1024;
	if(!ok && errorOut)
		*errorOut = reply->error() != QNetworkReply::NoError
			? reply->errorString()
			: QStringLiteral("download too small");
	reply->deleteLater();
	if(!ok)
		QFile::remove(path);
	return ok;
}

static QVersionNumber parseVersion(const QString &s)
{
	QString clean;
	for(QChar c : s.trimmed())
	{
		if(c.isDigit() || c == QLatin1Char('.'))
			clean.append(c);
	}
	while(clean.endsWith(QLatin1Char('.')))
		clean.chop(1);
	if(clean.isEmpty())
		return QVersionNumber(0, 0, 0);
	return QVersionNumber::fromString(clean);
}

static QString readLocalVersion(const QString &appDir)
{
	QFile f(QDir(appDir).filePath(QStringLiteral("version.txt")));
	if(f.open(QIODevice::ReadOnly | QIODevice::Text))
	{
		const QString v = QString::fromUtf8(f.readLine()).trimmed();
		if(!v.isEmpty())
			return v;
	}
	return QCoreApplication::applicationVersion();
}

static QString sessionUrlFromDoc(const QJsonObject &doc)
{
	for(const char *key : {"cloudps", "chiaki", "update"})
	{
		const QJsonObject node = doc.value(QLatin1String(key)).toObject();
		const QString u = node.value(QStringLiteral("sessionServerUrl")).toString().trimmed();
		if(!u.isEmpty())
			return u.endsWith(QLatin1Char('/')) ? u.chopped(1) : u;
	}
	const QString top = doc.value(QStringLiteral("sessionServerUrl")).toString().trimmed();
	if(!top.isEmpty())
		return top.endsWith(QLatin1Char('/')) ? top.chopped(1) : top;
	return {};
}

struct UpdateInfo
{
	bool enabled = true;
	QString version;
	QString packageUrl;
	QString packageSha256;
	qint64 packageSizeBytes = 0;
	bool mandatory = false;
};

static UpdateInfo updateFromDoc(const QJsonObject &doc)
{
	UpdateInfo info;
	const QJsonObject u = doc.value(QStringLiteral("update")).toObject();
	if(u.isEmpty())
		return info;
	if(u.contains(QStringLiteral("enabled")))
		info.enabled = u.value(QStringLiteral("enabled")).toBool(true);
	info.version = u.value(QStringLiteral("version")).toString().trimmed();
	info.packageUrl = u.value(QStringLiteral("packageUrl")).toString().trimmed();
	info.packageSha256 = u.value(QStringLiteral("packageSha256")).toString().trimmed().toLower().remove(QLatin1Char(' '));
	info.packageSizeBytes = static_cast<qint64>(u.value(QStringLiteral("packageSizeBytes")).toDouble());
	info.mandatory = u.value(QStringLiteral("mandatory")).toBool(false);
	return info;
}

static UpdateInfo updateFromManifest(const QJsonObject &m)
{
	UpdateInfo info;
	info.enabled = true;
	info.version = m.value(QStringLiteral("version")).toString().trimmed();
	info.packageUrl = m.value(QStringLiteral("packageUrl")).toString().trimmed();
	info.packageSha256 = m.value(QStringLiteral("packageSha256")).toString().trimmed().toLower().remove(QLatin1Char(' '));
	info.packageSizeBytes = static_cast<qint64>(m.value(QStringLiteral("packageSizeBytes")).toDouble());
	return info;
}

static bool extractZip(const QString &zipPath, const QString &destDir, QString *errorOut)
{
	QDir().mkpath(destDir);
	// Windows 10+ ships tar.exe that can extract zip.
	QString tar = QStringLiteral("tar");
#if defined(Q_OS_WIN)
	const QString systemTar = qEnvironmentVariable("SystemRoot") + QStringLiteral("\\System32\\tar.exe");
	if(QFileInfo::exists(systemTar))
		tar = systemTar;
#endif
	QProcess proc;
	proc.setProgram(tar);
	proc.setArguments({QStringLiteral("-xf"), zipPath, QStringLiteral("-C"), destDir});
	proc.start();
	if(!proc.waitForFinished(10 * 60 * 1000) || proc.exitCode() != 0)
	{
		// Fallback: PowerShell Expand-Archive
		QProcess ps;
		ps.setProgram(QStringLiteral("powershell.exe"));
		ps.setArguments({
			QStringLiteral("-NoProfile"),
			QStringLiteral("-ExecutionPolicy"), QStringLiteral("Bypass"),
			QStringLiteral("-Command"),
			QStringLiteral("Expand-Archive -LiteralPath '%1' -DestinationPath '%2' -Force")
				.arg(QDir::toNativeSeparators(zipPath), QDir::toNativeSeparators(destDir))
		});
		ps.start();
		if(!ps.waitForFinished(10 * 60 * 1000) || ps.exitCode() != 0)
		{
			if(errorOut)
				*errorOut = QStringLiteral("extract failed: %1 / %2")
					.arg(QString::fromLocal8Bit(proc.readAllStandardError()))
					.arg(QString::fromLocal8Bit(ps.readAllStandardError()));
			return false;
		}
	}
	return true;
}

static QString findPayloadRoot(const QString &stageDir)
{
	const QFileInfoList children = QDir(stageDir).entryInfoList(QDir::Dirs | QDir::Files | QDir::NoDotAndDotDot);
	if(children.size() == 1 && children.first().isDir())
		return children.first().absoluteFilePath();
	return stageDir;
}

#if defined(Q_OS_WIN)
static bool winReplaceFile(const QString &src, const QString &dst, QString *errorOut)
{
	const QString dstOld = dst + QStringLiteral(".old");
	QFile::remove(dstOld);
	// If destination is locked (running EXE/DLL), rename it out of the way first.
	if(QFileInfo::exists(dst))
	{
		if(!MoveFileExW(reinterpret_cast<LPCWSTR>(dst.utf16()),
				reinterpret_cast<LPCWSTR>(dstOld.utf16()),
				MOVEFILE_REPLACE_EXISTING))
		{
			// Not locked — try normal overwrite
			if(!QFile::remove(dst) && QFileInfo::exists(dst))
			{
				if(errorOut)
					*errorOut = QStringLiteral("cannot replace %1 (winerr %2)").arg(dst).arg(GetLastError());
				return false;
			}
		}
	}
	if(!QFile::copy(src, dst))
	{
		if(errorOut)
			*errorOut = QStringLiteral("copy failed %1 -> %2").arg(src, dst);
		return false;
	}
	return true;
}
#endif

static bool applyPayload(const QString &payloadRoot, const QString &appDir, QString *errorOut)
{
	QDirIterator it(payloadRoot, QDir::Files | QDir::Dirs | QDir::NoDotAndDotDot, QDirIterator::Subdirectories);
	while(it.hasNext())
	{
		it.next();
		const QFileInfo fi = it.fileInfo();
		const QString rel = QDir(payloadRoot).relativeFilePath(fi.absoluteFilePath());
		const QString dest = QDir(appDir).filePath(rel);
		if(fi.isDir())
		{
			QDir().mkpath(dest);
			continue;
		}
		QDir().mkpath(QFileInfo(dest).absolutePath());
#if defined(Q_OS_WIN)
		QString err;
		if(!winReplaceFile(fi.absoluteFilePath(), dest, &err))
		{
			// Soft-fail non-critical files (bat/ps1 may be fine to skip)
			const QString name = fi.fileName().toLower();
			if(name.endsWith(QLatin1String(".exe")) || name.endsWith(QLatin1String(".dll")))
			{
				if(errorOut)
					*errorOut = err;
				return false;
			}
		}
#else
		QFile::remove(dest);
		if(!QFile::copy(fi.absoluteFilePath(), dest))
		{
			if(errorOut)
				*errorOut = QStringLiteral("copy failed %1").arg(dest);
			return false;
		}
#endif
	}
	return true;
}

static void cleanupOldFiles(const QString &appDir)
{
	QDirIterator it(appDir, {QStringLiteral("*.old")}, QDir::Files, QDirIterator::Subdirectories);
	while(it.hasNext())
	{
		it.next();
		QFile::remove(it.filePath());
	}
}

} // namespace

CloudPsAutoUpdateResult CloudPsAutoUpdater::run(const QStringList &relaunchArgs)
{
	CloudPsAutoUpdateResult result;

#if !defined(Q_OS_WIN)
	Q_UNUSED(relaunchArgs);
	result.checked = true;
	result.sessionServerUrl = QString::fromUtf8(kFallbackSessionUrl);
	return result;
#else
	if(qEnvironmentVariableIsSet("CLOUDPS_SKIP_UPDATE")
		|| relaunchArgs.contains(QStringLiteral("--skip-update")))
	{
		result.checked = true;
		result.message = QStringLiteral("update skipped");
		cleanupOldFiles(QCoreApplication::applicationDirPath());
		return result;
	}

	const QString appDir = QCoreApplication::applicationDirPath();
	cleanupOldFiles(appDir);

	QString err;
	QByteArray raw = httpGet(QUrl(QString::fromUtf8(kConfigUrl)), 20000, &err);
	QJsonObject doc;
	UpdateInfo update;
	QString sessionUrl;

	if(!raw.isEmpty())
	{
		if(raw.startsWith("\xEF\xBB\xBF"))
			raw = raw.mid(3);
		doc = QJsonDocument::fromJson(raw).object();
		sessionUrl = sessionUrlFromDoc(doc);
		update = updateFromDoc(doc);
	}

	if(update.version.isEmpty() || update.packageUrl.isEmpty())
	{
		QString manErr;
		QByteArray man = httpGet(QUrl(QString::fromUtf8(kManifestUrl)), 20000, &manErr);
		if(!man.isEmpty())
		{
			if(man.startsWith("\xEF\xBB\xBF"))
				man = man.mid(3);
			const QJsonObject m = QJsonDocument::fromJson(man).object();
			update = updateFromManifest(m);
			if(sessionUrl.isEmpty())
				sessionUrl = m.value(QStringLiteral("sessionServerUrl")).toString().trimmed();
		}
	}

	if(sessionUrl.isEmpty())
		sessionUrl = QString::fromUtf8(kFallbackSessionUrl);
	if(sessionUrl.endsWith(QLatin1Char('/')))
		sessionUrl.chop(1);
	result.sessionServerUrl = sessionUrl;
	result.checked = true;

	if(!update.enabled || update.version.isEmpty() || update.packageUrl.isEmpty())
	{
		result.message = QStringLiteral("no update block");
		return result;
	}

	const QString localVer = readLocalVersion(appDir);
	if(parseVersion(update.version) <= parseVersion(localVer))
	{
		result.message = QStringLiteral("up to date (%1)").arg(localVer);
		return result;
	}

	QProgressDialog progress(
		QCoreApplication::translate("CloudPsAutoUpdater", "CloudPS update %1 → %2").arg(localVer, update.version),
		QCoreApplication::translate("CloudPsAutoUpdater", "Cancel"),
		0, 0);
	progress.setWindowTitle(QStringLiteral("CloudPS"));
	progress.setMinimumDuration(0);
	progress.setValue(0);
	progress.show();
	QCoreApplication::processEvents();

	const QString cacheDir = QStandardPaths::writableLocation(QStandardPaths::AppLocalDataLocation)
		+ QStringLiteral("/update-cache");
	QDir().mkpath(cacheDir);
	const QString zipPath = QDir(cacheDir).filePath(QStringLiteral("cloudps-share-%1.zip").arg(update.version));
	const QString stageDir = QDir(cacheDir).filePath(QStringLiteral("staging-%1").arg(update.version));

	QString dlErr;
	if(!httpDownloadToFile(QUrl(update.packageUrl), zipPath, &progress, &dlErr))
	{
		result.message = QStringLiteral("download failed: %1").arg(dlErr);
		if(update.mandatory)
		{
			QMessageBox::critical(nullptr, QStringLiteral("CloudPS"),
				QCoreApplication::translate("CloudPsAutoUpdater",
					"A required update could not be downloaded.\n%1").arg(dlErr));
		}
		return result;
	}

	if(progress.wasCanceled())
	{
		result.message = QStringLiteral("canceled");
		return result;
	}

	const qint64 gotBytes = QFileInfo(zipPath).size();
	if(update.packageSizeBytes > 0 && gotBytes != update.packageSizeBytes)
	{
		result.message = QStringLiteral("size mismatch (%1 vs %2)").arg(gotBytes).arg(update.packageSizeBytes);
		QFile::remove(zipPath);
		if(update.mandatory)
		{
			QMessageBox::critical(nullptr, QStringLiteral("CloudPS"),
				QCoreApplication::translate("CloudPsAutoUpdater",
					"Update download was incomplete. Please try again."));
		}
		return result;
	}

	if(!update.packageSha256.isEmpty())
	{
		progress.setLabelText(QCoreApplication::translate("CloudPsAutoUpdater", "Verifying package…"));
		QCoreApplication::processEvents();
		QFile zf(zipPath);
		if(!zf.open(QIODevice::ReadOnly))
		{
			result.message = QStringLiteral("cannot open zip for hash");
			return result;
		}
		QCryptographicHash hash(QCryptographicHash::Sha256);
		if(!hash.addData(&zf))
		{
			result.message = QStringLiteral("hash failed");
			return result;
		}
		const QString got = QString::fromLatin1(hash.result().toHex());
		if(got != update.packageSha256)
		{
			result.message = QStringLiteral("SHA-256 mismatch");
			QFile::remove(zipPath);
			if(update.mandatory)
			{
				QMessageBox::critical(nullptr, QStringLiteral("CloudPS"),
					QCoreApplication::translate("CloudPsAutoUpdater",
						"Update package failed integrity check."));
			}
			return result;
		}
	}

	progress.setLabelText(QCoreApplication::translate("CloudPsAutoUpdater", "Installing update…"));
	progress.setMaximum(0);
	QCoreApplication::processEvents();

	QDir(stageDir).removeRecursively();
	QString exErr;
	if(!extractZip(zipPath, stageDir, &exErr))
	{
		result.message = exErr;
		return result;
	}

	const QString payload = findPayloadRoot(stageDir);
	if(!QFileInfo::exists(QDir(payload).filePath(QStringLiteral("CloudPS.exe"))))
	{
		result.message = QStringLiteral("package missing CloudPS.exe");
		return result;
	}

	QString applyErr;
	if(!applyPayload(payload, appDir, &applyErr))
	{
		result.message = applyErr;
		if(update.mandatory)
		{
			QMessageBox::critical(nullptr, QStringLiteral("CloudPS"),
				QCoreApplication::translate("CloudPsAutoUpdater",
					"Could not apply update:\n%1").arg(applyErr));
		}
		return result;
	}

	{
		QFile vf(QDir(appDir).filePath(QStringLiteral("version.txt")));
		if(vf.open(QIODevice::WriteOnly | QIODevice::Truncate | QIODevice::Text))
			vf.write(update.version.toUtf8());
	}

	QStringList args = relaunchArgs;
	args.removeAll(QStringLiteral("--skip-update"));
	args.prepend(QStringLiteral("--skip-update"));
	// Ensure session server is passed on relaunch
	bool hasSession = false;
	for(int i = 0; i < args.size(); ++i)
	{
		if(args.at(i) == QLatin1String("--session-server") || args.at(i).startsWith(QLatin1String("--session-server=")))
		{
			hasSession = true;
			break;
		}
	}
	if(!hasSession && !sessionUrl.isEmpty())
	{
		args.append(QStringLiteral("--session-server"));
		args.append(sessionUrl);
	}

	progress.close();
	QMessageBox::information(nullptr, QStringLiteral("CloudPS"),
		QCoreApplication::translate("CloudPsAutoUpdater",
			"App updated. Click OK to launch."));

	const QString exePath = QDir(appDir).filePath(QStringLiteral("CloudPS.exe"));
	qputenv("CLOUDPS_SKIP_UPDATE", "1");
	if(!QProcess::startDetached(exePath, args, appDir))
	{
		result.message = QStringLiteral("updated but relaunch failed");
		QMessageBox::information(nullptr, QStringLiteral("CloudPS"),
			QCoreApplication::translate("CloudPsAutoUpdater",
				"Updated to %1. Please start CloudPS again.").arg(update.version));
		return result;
	}

	result.updated = true;
	result.message = QStringLiteral("updated to %1").arg(update.version);
	return result;
#endif
}

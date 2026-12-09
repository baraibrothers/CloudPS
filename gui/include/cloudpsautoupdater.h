#ifndef CHIAKI_CLOUDPSAUTOUPDATER_H
#define CHIAKI_CLOUDPSAUTOUPDATER_H

#include <QString>
#include <QStringList>

/**
 * In-process CloudPS updater for customers who launch CloudPS.exe directly
 * (no CloudPS.bat). Fetches ps5cloud.json / update-manifest, downloads the
 * package zip, verifies SHA-256, applies over the install dir, then the caller
 * should relaunch and exit when updated==true.
 */
struct CloudPsAutoUpdateResult
{
	bool updated = false;          // true → new process started; caller must quit
	bool checked = false;          // true → config was fetched (or skipped intentionally)
	QString sessionServerUrl;      // from config, may be empty
	QString message;               // human-readable status / error (non-fatal)
};

namespace CloudPsAutoUpdater
{
	/** Run before the main window. Safe to call on non-Windows (no-op). */
	CloudPsAutoUpdateResult run(const QStringList &relaunchArgs);
}

#endif

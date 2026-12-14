# CloudPS auto-update

## Flow (customers)

Customers normally double-click **`CloudPS.exe`**. On startup the EXE:

1. Fetches **`ps5cloud.json`** from GitHub (`update.*` + `cloudps.sessionServerUrl`).
2. Falls back to `https://cloudps5.knightflix.in/download/update-manifest.json` if needed.
3. Compares `update.version` to local `version.txt` (or the built-in app version).
4. If newer: downloads `packageUrl`, checks `packageSizeBytes` when set, verifies `packageSha256`, extracts over the install folder (Windows rename-replace for the running EXE/DLLs), writes `version.txt`, shows “App updated. Click OK to launch.”, then relaunches with `--skip-update` and exits.
5. If already current (or update skipped): continues into the app and ensures a session-server URL is set (from JSON, or `https://cloudps5.knightflix.in`).

Optional helpers live under `tools\` (`CloudPS.bat` / `CloudPS-OpenGL.bat`) so customers are not tempted to launch a `.bat` instead of `CloudPS.exe`. Those bats still run `cloudps-auto-update.ps1` then start the EXE.

Skip flags: `--skip-update` or env `CLOUDPS_SKIP_UPDATE=1`.

## Stack / Oracle

- **No new container** — existing `client-dist` (`:18081`) already serves the zip.
- **Oracle Caddy** already proxies `/download/*` → Chromebox `:18081`. No new route required.

## Publish an update

1. **Token:** Release creates `.github/token.txt` automatically if it is missing or empty (gitignored). Paste a GitHub PAT with Contents write on `baraibrothers/Button-config`, then re-run Release. See also `.github/token.txt.example`.
2. Release asks for the Chromebox SSH password up front and proves `root@` login (`192.168.1.7` via LAN or Tailscale/haos). It tries a Tailscale hop automatically; if login still fails it **aborts before any version bump or build**. Non-interactive: set `CHROMEBOX_SSH_PASS` first.
3. Run `scripts\build-chiaki-share.bat` and answer **N** (Release), or `CLOUDPS_RELEASE=1` / `-Release`.

Release does:

- Preflight: prompt SSH password + prove login (abort if fail — no version change)
- Bump version from live `ps5cloud.json`
- Package + upload Chromebox `client-files/` (`cloudps-share.zip`, one versioned zip, `update-manifest.json`, `versions.json`). Download page shows current only — no previous-version links.
- Push `ps5cloud.json` to GitHub via the token (raw URL below)

Target JSON: https://raw.githubusercontent.com/baraibrothers/Button-config/refs/heads/main/ps5cloud.json

Non-interactive: `CLOUDPS_TESTING=1` or `CLOUDPS_RELEASE=1`, or pass `-Testing` / `-Release` to the `.ps1`.

If `token.txt` is missing, the script still prints the JSON and tells you to create the token file (manual paste remains a fallback).

## Example JSON shape

See `docs/setup/ps5cloud.json.example`.

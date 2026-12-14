# Feature log

Append new entries at the top. Do not put secrets here.

## 2026-12-14 — Package .bat launchers under tools/

- **What**: Next `build-chiaki-share` puts `CloudPS.bat` / `CloudPS-OpenGL.bat` in `tools\` (not next to `CloudPS.exe`). Launchers resolve `APPDIR` to the package root. Packaged README + setup docs tell customers to open the EXE.
- **Why**: Users were launching the root `.bat` instead of `CloudPS.exe`.
- **Paths**: `scripts/build-chiaki-share.ps1`; `docs/setup/{cloudps-auto-update,share-and-deploy,managed-session}.md`.
- **Needs**: next client package/build (no session-server change).

## 2026-12-14 — Clear Needs attention when CloudPS is closed

- **What**: Leaving while waiting for Accept (`pending` / RESUME) abandons the prompt: banked time → `paused` (progress kept); fresh pending → revoked. Client calls `POST /v1/sessions/{id}/abandon` on quit; sweeper does the same if polls stop (`pending_abandon_grace_sec`, default 90s). Re-open CloudPS to request Accept again.
- **Why**: Accept does nothing if the customer app is closed; the card should not stay in Needs attention.
- **Paths**: `session-server` `abandon_pending_lease`, client `/abandon` + `/pause` on pending, `sweep_expired`; `gui/src/sessionserverclient.cpp` cleanupLease.
- **Needs**: redeploy session-server; rebuild CloudPS for immediate abandon on quit (sweeper covers old clients).

## 2026-12-11 — Booking API: customer session phase + live time left

- **What**: `/v1/booking/orders*` responses now include additive, read-only `phase` (`queued|live|paused|reconnecting|completed|ended|cancelled|expired`), `seconds_remaining`, `server_time`, and a `session` object (`lease_id`, `lease_status`, `started_at`, `ends_at`, `finished_at`, `seconds_remaining`, `last_heartbeat_at`). `GET /v1/booking/orders?ids=a,b,c` batch-filters by `external_order_id` (max 200).
- **Why**: GameVault’s Cloud Play order page needs a professional timeline, a realtime “time left” countdown, and a “session completed” state — previously the API only said `open|consumed` with no lease info, so GameVault could not tell live from finished.
- **Design**: Derived from the linked lease at read time (no schema/data changes, no writes). Overdue-but-not-yet-swept active leases already read as `completed`. `started_at` = first `lease_approve` audit row (stable across pause/resume); `finished_at` = last `lease_ended|expired|revoked` audit row (fallback: lease `ends_at`). Paused/reconnecting expose banked seconds. Terminal phases are final so clients can stop polling.
- **Paths**: `session-server/app/booking.py` (`compute_order_session`, `prepaid_order_out`, `list_prepaid_orders`), `app/schemas.py` (`PrepaidSessionOut`, `PrepaidOrderOut`), `app/routers/booking.py` (`ids` filter), `tests/test_booking.py` (+6 tests, 41 total), `session-server/README.md`.
- **Compatibility**: purely additive JSON; existing GameVault fields unchanged. No DB migration, `/var/lib/cloudps` untouched. Auto-update/release files not touched.
- **Needs**: redeploy session-server (`scripts/push-chiaki-stack` — data-preserving). GameVault falls back to its own stored snapshot until then.

## 2026-12-11 — Release asks SSH password + proves login before version bump

- **What**: `build-chiaki-share` Release mode prompts for Chromebox SSH password (or uses `CHROMEBOX_SSH_PASS`) and verifies a real `root@` login via paramiko before bumping version / CMake / publishing JSON. Password is reused for the Chromebox upload.
- **Why**: Port-22 open was not enough; wrong/missing password used to fail only after version was already registered.
- **Paths**: `scripts/build-chiaki-share.ps1`, `scripts/build-chiaki-share.bat`, `docs/setup/cloudps-auto-update.md`.

## 2026-12-11 — Download page: current build only (no previous links)

- **What**: Removed “Previous versions” from `chiaki-stack/client-files/index.html`. Release keeps **1** versioned zip (`KEEP_VERSIONED=1` + local prune). `versions.json` records only the current build. `push-chiaki-stack` now excludes `client-files/cloudps-share-*.zip` from `rsync --delete` so stack deploys no longer wipe the retained archive.
- **Why**: Previous-version links 404’d after stack push deleted versioned zips while leaving a stale `versions.json`.
- **Paths**: `chiaki-stack/client-files/index.html`, `versions.json`, `scripts/build-chiaki-share.ps1`, `scripts/push-chiaki-stack.py`, `docs/setup/cloudps-auto-update.md`.

## 2026-12-11 — Admin console redesign + realtime timers

- **What**: Dashboard rebuilt as a dark sidebar admin console (Overview, Sessions, Prepaid orders, Consoles, Tailscale, Devices, Audit log) with hash-routed views (last view remembered in `localStorage`, so POST redirects land back on the same tab). Login page restyled. Layout only: no routes, form actions, field names, or `confirm()` guards changed.
- **Realtime**: per-timer countdown on a monotonic clock; polls read-only `GET /v1/admin/leases` every 2s and soft-refreshes the panels (`data-live`) the moment a lease starts/pauses/ends/changes (skips panels being edited); 15s fallback refresh; refresh on tab focus; `<noscript>` meta-refresh fallback. Timer turns amber under 10 min, red under 2 min.
- **Why**: Old page was a single long scroll and timers only moved on manual reload.
- **Paths**: `session-server/app/templates/dashboard.html`, `session-server/app/templates/login.html`. Tests (35) pass unchanged.
- **Follow-ups**: none.

## 2026-12-11 — Durable CloudPS data bind-mount (booking-safe deploys)

- **What**: Session SQLite moves to host bind-mount `/var/lib/cloudps` → `/data` (was named volume `cloudps-session-data`). `push-chiaki-stack` migrates legacy volumes once, never overwrites `.env`, never volume-prunes; verifies `session.db` + `BOOKING_API_KEY` presence after recreate. Admin purge still skips `prepaid_orders`.
- **Why**: Live booking API prepaid queue / leases / `BOOKING_API_KEY` must survive every stack push the same way GameXVault data does.
- **Paths**: `chiaki-stack/docker-compose.yml`, `scripts/push-chiaki-stack.py`, `.cursor/rules/data-isolation.mdc`, `notes/09-data-isolation-and-deploy.md`.
- **Needs**: next `push-chiaki-stack` migrates existing volume into `/var/lib/cloudps` if needed; leave legacy volumes unpruned.

## 2026-12-11 — GameVault booking API (prepaid queue + Accept link)

- **What**: CloudPS `/v1/booking/*` for GameVault after UPI APPROVE — availability ETA, prepaid orders (idempotent on GameVault `orders.id`), cancel-while-open, dashboard open-order list + Accept dropdown. Banked resume does not consume prepaid.
- **Why**: GameVault owns Cloud Admin UI / rental SKUs / UPI; CloudPS owns leases + FIFO booking queue + human Accept.
- **Paths**: `session-server/app/booking.py`, `routers/booking.py`, models `PrepaidOrder` + `Lease.prepaid_order_id`, `deps.require_booking_api_key`, dashboard Accept form; env `BOOKING_API_KEY` / `BOOKING_ORDER_TTL_DAYS`; `chiaki-stack/docker-compose.yml`; contract in `session-server/README.md`; tests `tests/test_booking.py`.
- **Needs**: set `BOOKING_API_KEY` on Chromebox stack `.env` and share with GameVault; deploy session-server.

## 2026-12-10 — Release aborts if Chromebox SSH is down (before version bump)

- **What**: `build-chiaki-share` Release preflights Chromebox SSH (LAN + Tailscale hop) **before** bumping `CHIAKI_VERSION` / building / uploading / GitHub publish. Failure → clear abort, no version change.
- **Why**: A prior Release advanced the version while Chromebox was unreachable, leaving a half-shipped state.
- **Paths**: `scripts/build-chiaki-share.ps1` (`Ensure-ChromeboxReachableForRelease`), `scripts/build-chiaki-share.bat`.
- **Needs**: Tailscale/LAN to `192.168.1.7` (or `CHROMEBOX_HOST`) before choosing Release (N).

## 2026-12-10 — Managed stream opens fullscreen by default

- **What**: CloudPS managed sessions honour Settings window type (default **Fullscreen**) when the PS5 stream starts. Shortcuts: **F11**, **Alt+Enter**, and double-click (on by default).
- **Why**: `SessionServerClient::makeConnectInfo()` always passed `fullscreen=false`, so managed streams stayed windowed even though the default window type is Fullscreen; `createSession` never emitted `windowTypeUpdated` on that path.
- **Paths**: `gui/src/sessionserverclient.cpp`, `gui/src/qmlbackend.cpp`, `gui/src/qmlmainwindow.cpp`, `gui/include/settings.h`.
- **Needs**: rebuild+Release client so customers get auto-fullscreen.

## 2026-12-10 — Browser tab favicon on admin + download pages

- **What**: Favicon from `assets/Icon.png` (resized PNG) on session-server login/dashboard (`/static/favicon.png`) and client download page.
- **Why**: New browser tabs showed a generic icon; brand should match the CloudPS app icon.
- **Paths**: `session-server/app/static/favicon.png`, templates `login.html`/`dashboard.html`; `chiaki-stack/client-files/favicon.png` + `index.html`.
- **Needs**: none for live (deployed into running container + client-files); next full `push-chiaki-stack` rebakes image.

## 2026-12-10 — Release syncs Windows File version with package version

- **What**: Before compile, Release sets `CHIAKI_VERSION_*` in `CMakeLists.txt` (and `gui/chiaking.rc`) from `AppVersion`. Explorer “File version” and in-app `Qt.application.version` match `version.txt` / `ps5cloud.json`.
- **Why**: 1.10.4/1.10.5 packages bumped `version.txt` only; EXE stayed `1.10.1.0` from stale CMake/`chiaking.rc.in`.
- **Paths**: `scripts/build-chiaki-share.ps1` (`Set-SourceAppVersion`), `CMakeLists.txt`, `gui/chiaking.rc(.in)`.
- **Needs**: one Release rebuild so a new EXE embeds the matching VERSIONINFO.

## 2026-12-10 — Update success dialog + incomplete-download check

- **What**: After a successful in-EXE apply, show “App updated. Click OK to launch.” before relaunch. If `packageSizeBytes` is set and the downloaded zip size differs, show “Update download was incomplete” instead of a misleading SHA failure.
- **Why**: Truncated CDN `cloudps-share.zip` (~31MB vs ~214MB) made SHA fail after download UI hit 100%; customers saw a critical error even though the flow looked finished.
- **Paths**: `gui/src/cloudpsautoupdater.cpp`; Chromebox `client-files/cloudps-share.zip` restored from `cloudps-share-1.10.4.zip`.
- **Needs**: rebuild+Release so customers get the new dialog text; size check helps on current JSON immediately once a build that includes it ships.

## 2026-12-10 — GitHub ps5cloud.json push via curl (PowerShell `?` URL fix)

- **What**: Release publish uses `curl.exe` with `'{0}?ref={1}' -f $apiBase,$Branch` (never `"$api?ref=…"`). Live `1.10.4` pushed (`mandatory: true`, SHA `42e8c17a…`).
- **Why**: Windows PowerShell mangled the Contents API query string → “Invalid URI: The hostname could not be parsed” / curl Bad hostname after Chromebox upload succeeded.
- **Paths**: `scripts/build-chiaki-share.ps1` (`Publish-Ps5CloudJsonToGitHub`).
- **Needs**: none; next Release should auto-push when `.github/token.txt` is set.

## 2026-12-10 — Release auto-pushes ps5cloud.json via .github/token.txt

- **What**: `build-chiaki-share` Release pushes `ps5cloud.json` to `baraibrothers/Button-config` through the GitHub Contents API. Token from gitignored `.github/token.txt` (or `BUTTON_CONFIG_TOKEN` / `GITHUB_TOKEN`). Example at `.github/token.txt.example`.
- **Why**: Operators should not hand-paste JSON after every release.
- **Paths**: `scripts/build-chiaki-share.ps1`, `.gitignore`, `docs/setup/cloudps-auto-update.md`.
- **Needs**: create `.github/token.txt` with a PAT (contents:write on Button-config) if missing.

## 2026-12-10 — In-EXE auto-update (no bat required)

- **What**: `CloudPS.exe` checks `ps5cloud.json` / `update-manifest.json` on startup, downloads+verifies+applies the zip (Windows rename-replace for running EXE/DLLs), relaunches with `--skip-update`, and sets `session-server` from JSON when the CLI flag is missing. `CloudPS.bat` remains optional.
- **Why**: Customers double-click the EXE; bat-only update never ran for them.
- **Paths**: `gui/src/cloudpsautoupdater.cpp`, `gui/src/main.cpp`, `docs/setup/cloudps-auto-update.md`.
- **Needs**: ship a release that includes this binary (existing installs still need one bat/manual zip to reach this build).

## 2026-12-10 — Auto-update download fix + same-PC identity

- **What**: (1) `cloudps-auto-update.ps1` downloads the ~200MB zip via `curl.exe` (fallback WebClient). Windows PowerShell `Invoke-WebRequest` fails/hangs on that package and left 0-byte cache files. (2) Dashboard shows **PC hostname** first + short machine fingerprint. (3) Register rebinds by unique `label` when MAC hash shifts. (4) Client fingerprint no longer requires NICs `IsUp`.
- **Why**: Auto-update looked broken after publishing 1.10.2; same PC could look new after adapter up/down or admin only saw `cloudps-xxxxxx`.
- **Paths**: `scripts/cloudps-auto-update.ps1`; `gui/src/sessionserverclient.cpp`; `session-server` services/schemas/dashboard/tests.
- **Needs**: Chromebox reachable (Tailscale) to deploy session-server + upload client release.

## 2026-12-10 — Release Chromebox upload quoting fix

- **What**: `Publish-ClientFilesToChromebox` writes a temp `.py` and passes paths via env (no `python -c`); zip finalize retries when the share zip is locked. Release `1.10.2` uploaded to Chromebox `client-files/`.
- **Why**: PowerShell stripped quotes in inline Python (`os.environ.get(CHROMEBOX_HOST, 192.168.1.7)` SyntaxError); stuck `push-chiaki-stack` also held the zip.
- **Paths**: `scripts/build-chiaki-share.ps1`; Chromebox `/opt/cloudps/client-files/`.
- **Needs**: paste printed JSON into GitHub `Button-config/ps5cloud.json` (`update.version` `1.10.2`, SHA `3db78f52…`).

## 2026-12-09 — CloudPS auto-update via ps5cloud.json

- **What**: `CloudPS.bat` runs `cloudps-auto-update.ps1` before launch. Fetches GitHub `ps5cloud.json` `update.*`; if remote version > local `version.txt`, downloads zip from `packageUrl`, verifies SHA-256, applies over install dir, then launches `CloudPS.exe`. Fallback manifest: `/download/update-manifest.json` on existing `client-dist` (no new container). Oracle `/download/` proxy unchanged.
- **Why**: Push client updates without hand-copying zips to every PC.
- **Paths**: `scripts/cloudps-auto-update.ps1`, `scripts/build-chiaki-share.ps1`, `docs/setup/cloudps-auto-update.md`, `docs/setup/ps5cloud.json.example`.
- **Needs**: publish JSON on Button-config; rebuild+push zip; paste printed SHA into `update.packageSha256`.

## 2026-12-09 — Reconnect needs admin Accept; hide Add Manual Host

- **What**: After disconnect, banked remaining time is shown on the session gate. Reconnect re-queues the same lease as **pending** (not auto-grant). Admin Accept resumes banked seconds with a fresh PIN (no stored PS5 keys); Deny discards banked time. Removed **Add Manual Host** from the CloudPS toolbar.
- **Why**: Operators want to re-approve resumes; customers should see time left and not add manual hosts.
- **Paths**: `session-server` services/client/admin/dashboard/tests; `gui` SessionGateView/MainView/sessionserverclient.
- **Needs**: redeploy session-server + rebuild CloudPS.

## 2026-12-09 — Pause/resume leases + hide RemindDialog + custom admin time

- **What**: (1) CloudPS hides all Steam/PSN `RemindDialog` prompts. (2) Disconnect with time left → `POST /pause` banks `remaining_seconds` and frees the console; reconnect re-queues for admin Accept (see entry above). (3) Client still reminds at 10/5/2/1 min. (4) Dashboard/API: add any minutes, set absolute remaining, paused-leases card.
- **Why**: Proper time utilization on drop/reconnect; admins need arbitrary extend amounts; RemindDialogs are not part of CloudPS UX.
- **Paths**: `gui/src/qml/Main.qml`, `MainView.qml`, `sessionserverclient.*`, `qmlbackend.cpp`; `session-server` models/services/client/admin/dashboard/database/tests.
- **Needs**: superseded by admin re-Accept resume flow.

## 2026-12-09 — Never reuse PS5 regist/morning across leases

- **What**: PS5 grants always omit `regist_key`/`morning` so CloudPS ephemeral-regists every Accept. Lease end clears stored stream keys. Accept requires host+account+PIN (not stale keys). Client forces ephemeral regist when PIN+Account-ID are present.
- **Why**: Reusing keys after disconnect caused session request `0x80108b13` and early lease end on E2E retest.
- **Paths**: `session-server/app/routers/client.py`, `session-server/app/services.py`, `gui/src/sessionserverclient.cpp`, tests.
- **Needs**: session-server redeployed live; rebuild CloudPS for client-side belt-and-suspenders (server fix alone is enough).

## 2026-12-09 — deploy-session-server → cloudps

- **What**: Compat wrapper now targets `/opt/cloudps` + stack `cloudps` (was stale `/opt/chiaki-ps5` / `chiaki-ps5`).
- **Why**: User ran `deploy-session-server.bat` after rebuild; old defaults could create a second compose project.
- **Paths**: `scripts/deploy-session-server.ps1`, `scripts/deploy-session-server.bat`.

## 2026-12-09 — Harden push-chiaki-stack for WiFi/Tailscale

- **What**: Push probes SSH candidates, can auto-join Tailscale (haos `192.168.1.0/24`) when LAN is unreachable, excludes legacy share zips from the source tarball, retries large SFTP uploads with keepalive, and falls back health checks to `https://cloudps5.knightflix.in`.
- **Why**: This PC is on `192.168.0.x`; Chromebox `192.168.1.7` only routes via Tailscale. First push timed out / mid-upload EOF while packing a redundant ~190MB `chiaki-ng-share.zip` into the archive.
- **Paths**: `scripts/push-chiaki-stack.ps1`, `scripts/push-chiaki-stack.py`.
- **Needs**: none for deploy path; set `CHROMEBOX_SSH_PASS` (or SSH key) when non-interactive.

## 2026-12-09 — Fix lease ends_at timezone (immediate expire)

- **What**: Client treats naive ISO `ends_at` as UTC (append `Z` if missing). Server serializers emit UTC `Z`. Countdown no longer expires during connect when rem was mis-parsed as 0.
- **Why**: Post-deploy E2E: grant OK but lease ended in ~9s with Tailscale never sticking — IST client interpreted UTC `ends_at` as local → `seconds_remaining=0` → immediate `cleanupLease`.
- **Paths**: `gui/src/sessionserverclient.cpp` `parseServerUtc`, `session-server/app/schemas.py` `UtcDateTime`.
- **Needs**: rebuild CloudPS; redeploy session-server (client fix alone is enough).

## 2026-12-09 — Keep ActRemoteLink PIN pairing window open

- **What**: `pin_notify.elf` loader session no longer exits on `OK PIN…END`. PIN is published early via callback; socket stays open until PAIRING SUCCESS/FAILED/expired (~330s). Capture `pin/wait` defaults `reuse_ok=false`; reuse only while `holding`. Session-server stepwise capture also forces fresh PIN.
- **Why**: Closing the loader on END killed the PS5 regist UDP listener — SRC3 got ICMP refused even though TCP 9295 worked over Tailscale.
- **Paths**: `auto_capture/actremotelink_sender.py`, `auto_capture/server.py`, `session-server/app/capture.py`.
- **Needs**: redeploy `cloudps-ps5-capture` (+ session-server for capture client params).

## 2026-12-09 — Wait for PS5 Tailscale route before regist

- **What**: After lease grant `tailscale up`, CloudPS probes TCP `host:9295` (up to ~45s) before ephemeral regist / stream connect. Regist failures retry up to 3 times with a short re-probe. Regist search/response timeouts raised to 12s.
- **Why**: E2E showed Accept + grant OK, then lease ended in ~5–8s with Tailscale cleaned — subnet route to `192.168.1.21` was not ready when regist started.
- **Paths**: `gui/src/tailscalecontroller.cpp` `waitForHostReachable`, `gui/src/sessionserverclient.cpp`, `lib/src/regist.c`.
- **Needs**: rebuild `CloudPS.exe` (+ PackageOnly for share zip).

## 2026-12-09 — CMake project name CloudPS

- **What**: Root CMake `project(CloudPS)`, CPack package name CloudPS, GUI `OUTPUT_NAME CloudPS` (build produces `CloudPS.exe`), macOS bundle name CloudPS.
- **Why**: Project name matches customer product branding.
- **Paths**: `CMakeLists.txt`, `gui/CMakeLists.txt`, `scripts/build-chiaki-share.ps1`, `scripts/build-chiaki-windows-full.ps1`.

## 2026-12-09 — CloudPS EXE app icon

- **What**: Windows EXE / taskbar icon from `assets/Icon.png` → `gui/cloudps.ico` + `gui/res/cloudps-app-icon.png`.
- **Why**: Dedicated squircle controller icon for CloudPS branding.
- **Paths**: `gui/cloudps.ico`, `gui/chiaking.rc`, `gui/src/main.cpp`, `gui/res/resources.qrc`.

## 2026-12-09 — Customer session gate (no operator instructions)

- **What**: Gate screen title **CloudPS Session** + logo; removed “Fix on the dashboard…” / Tailscale operator text from customer errors. Offline/busy API details are plain customer language.
- **Why**: Customers should not see admin setup steps.
- **Paths**: `gui/src/qml/SessionGateView.qml`, `gui/src/sessionserverclient.cpp`, `session-server/app/services.py`.

## 2026-12-09 — CloudPS rebrand (customer-visible)

- **What**: Containers/stack → `cloudps` (`cloudps-session-server`, `cloudps-client-dist`, `cloudps-ps5-capture`); remote `/opt/cloudps`; volume `cloudps-session-data`. Packaged client → `CloudPS.exe` / `CloudPS.bat` / `cloudps-share.zip` under `dist/CloudPS-Win`. Web login/dashboard/download page + GameXVault `LOGO.png`. App display name/About/window icon CloudPS. Device usernames `cloudps-xxxxxx`.
- **Why**: Customer-facing product name is CloudPS (GameXVault brand).
- **Paths**: `chiaki-stack/docker-compose.yml`, `scripts/push-chiaki-stack.*`, `scripts/build-chiaki-share.*`, `session-server` templates/static, `gui` main/QML/resources, `docs/setup/managed-session.md`, `chiaki-stack/README.md`.
- **Needs**: rebuild GUI + PackageOnly; push stack; migrate volume from `chiaki-ps5_session-data` on first deploy.

## 2026-12-09 — Console availability (ping) + multi-console ready

- **What**: Dashboard shows each console’s live online/available status (TCP probe via host-networked `ps5-capture` `/reachability`). Session **request** reserves an enabled console that is online and not leased; if none → `503` (no time allocation). **Accept** re-checks online before starting the timed lease. Console `kind`: `ps5` | `ps4_pro` (add via `POST /v1/admin/consoles`). Lease stores `console_id`.
- **Why**: Don’t offer sessions when the PS5 is off; prepare for a second console (PS4 Pro).
- **Paths**: `session-server` models/services/admin/dashboard/`console_probe.py`, `auto_capture` `/reachability`, background ping loop in `main.py`.
- **Needs**: redeploy session-server + ps5-capture.

## 2026-12-09 — Stable per-PC device identity (machine_id / MAC hash)

- **What**: Chiaki registers with hashed NIC MAC(s) as `machine_id` + PC hostname as `label`. Server reuses the same `system_username` (Tailscale hostname) for that PC; only the device token rotates. No secrets written to Chiaki.conf.
- **Why**: Each launch previously created a new random `chiaki-xxxxxx`, filling the Devices list.
- **Paths**: `session-server` `register_device` + `machine_id` column; `gui/src/sessionserverclient.cpp` `machineFingerprint()`.

## 2026-12-09 — Tailscale auth-key mode (no API minting)

- **What**: Admin pastes a reusable `tskey-auth-…` key; on Accept the server hands that key to Chiaki. API token (`tskey-api-…`) is optional (cleanup only). Dashboard + `.env` use `TAILSCALE_AUTH_KEY` / `tailscale_auth_key`. Mis-pasted auth keys into the API field are auto-routed.
- **Why**: Operators preferred a stored auth key over minting via Tailscale API.
- **Paths**: `session-server/app/tailscale.py`, `services.resolve_tailscale_config`, admin dashboard/API, `.env.example`, `docs/setup/managed-session.md`.
- **Needs**: redeploy session-server; paste a fresh reusable auth key (revoke any key that was shared in chat).

## 2026-12-08 — Ephemeral PS5 regist from capture (no manual regist/morning)

- **What**: Accept no longer requires pre-saved `rp_regist_key`/morning. Capture Host + PSN Account-ID + Remote Play PIN is enough. Chiaki joins Tailscale, runs **in-memory** PS5 regist, streams, then `POST /v1/sessions/{id}/regist-keys` so the server stores keys for later leases. Dashboard labels match Chiaki register UI.
- **Why**: Operators were blocked because ActRemoteLink cannot invent regist/morning; those only appear after Chiaki register.
- **Paths**: `session-server` approve + `regist-keys`, `gui/src/sessionserverclient.cpp`, dashboard console card.
- **Needs**: rebuild Chiaki EXE + redeploy session-server.

## 2026-12-08 — Admin-approve before PIN capture + Tailscale grant

- **What**: Opening Chiaki now creates a **pending** lease (`202`) that appears on the web dashboard. Admin **Accept** (minutes) then triggers ActRemoteLink PIN capture + Tailscale auth-key mint + activate. Client polls until grant (`200`), joins Tailscale, streams. Deny cancels without capture.
- **Why**: Pair code / PIN must not be generated until the session is accepted and timed.
- **Tailscale**: Client rejects mock keys; `tailscale up` uses `--force-reauth` + Windows elevated retry. Server refuses placeholder tailnet `example.com`. Capture bundle reuses a fresh OK PIN / stepwise fallback to avoid proxy 500s.
- **Paths**: `session-server` services/client/admin/dashboard, `gui/src/sessionserverclient.cpp`, `gui/src/tailscalecontroller.cpp`, `auto_capture/server.py`, `session-server/app/capture.py`.
- **Deploy needed** on Chromebox `chiaki-ps5` + rebuild managed Chiaki for client poll/pending UI.

## 2026-12-08 — Auto ActRemoteLink capture on session grant

- **What**: ~~`POST /v1/sessions/request` auto-captured PIN before grant~~ **superseded** by admin-approve flow above. Capture still fills host/account_id/PIN; regist/morning remain admin-stored.
- **Needs**: PS5 bin loader `:9021` + agent `:31337` reachable from Chromebox. Local Windows checklist in `auto_capture/README.md`.
- **Paths**: `session-server/app/routers/client.py`, `services.refresh_console_from_capture`, `auto_capture/server.py`.

## 2026-12-08 — Chiaki session URL from shared Button.json

- **What**: `Chiaki-PS5.bat` resolves `chiaki.sessionServerUrl` at launch from GitHub raw [`Button.json`](https://raw.githubusercontent.com/baraibrothers/Button-config/refs/heads/main/Button.json) via `resolve-chiaki-config.ps1` (cache + fallback `https://cloudps5.knightflix.in`). No rebuild needed to change the endpoint.
- **Why**: Same config file already drives other Knightflix apps; keep Chiaki endpoints dynamic.
- **Paths**: `scripts/resolve-chiaki-config.ps1`, `scripts/build-chiaki-share.ps1`, packaged `Chiaki-PS5*.bat`.
- **JSON shape**: top-level `chiaki.sessionServerUrl` / `downloadUrl` / `captureUrl` (buttons array unchanged for other apps).

## 2026-12-08 — Chiaki clients use public domain

- **What**: Default `--session-server` / `PUBLIC_BASE_URL` / share zip bats / download page now `https://cloudps5.knightflix.in` (not LAN `192.168.1.7:18080`). Live Chromebox `.env` + `server_settings.public_base_url` updated; client zip re-packaged and uploaded.
- **Why**: Customers reach session leases through the public HTTPS front door.
- **Paths**: `scripts/build-chiaki-share.ps1`, `chiaki-stack/.env.example` + `docker-compose.yml`, `session-server` defaults, `chiaki-stack/client-files/`.

## 2026-12-08 — Public Caddy proxy `cloudps5.knightflix.in`

- **What**: On Oracle Caddy, added `cloudps5.knightflix.in` → Chromebox Tailscale `100.103.71.87`: `/` → session-server `:18080`, `/download/*` → client-dist `:18081`, `/capture/*` → ps5-capture `:18082`. Oracle SSH rolled back then lockdown again via Chromebox `/srv/admin/oracle-ssh/`.
- **Why**: Public HTTPS front door for chiaki-ps5; user adds DNS.
- **DNS**: A/AAAA `cloudps5.knightflix.in` → Oracle public `140.245.222.91` (Caddy auto-TLS after DNS).
- **Ops**: Unblock `rollback-oracle-ssh.sh`, edit `/etc/caddy/Caddyfile`, lock `lockdown-oracle-ssh.sh`.

## 2026-12-08 — Disconnect Tailscale when lease ends or Chiaki quits

- **What**: `cleanupLease` always runs Tailscale `logout` + `down`. App `aboutToQuit` forces lease end + disconnect. New `start()` clears any previous Tailscale identity before requesting a lease; join only happens after grant.
- **Why**: Customers must not stay on the tailnet after time is up or after closing Chiaki.
- **Paths**: `gui/src/sessionserverclient.cpp`, `gui/src/tailscalecontroller.cpp`, `gui/src/qmlbackend.cpp`.

## 2026-12-08 — Admin UI Tailscale API settings

- **What**: Dashboard card stores Tailscale API token / tailnet / tag / mock / public base URL in `server_settings` (DB overrides `.env`). JSON `GET|PUT /v1/admin/tailscale` never returns the raw key. Server still mints ephemeral auth keys per lease for Chiaki.
- **Why**: Operators can configure Tailscale from the web UI without editing Chromebox `.env` for every change; ready for public domain `PUBLIC_BASE_URL`.
- **Paths**: `session-server/app/models.py` (`ServerSettings`), `services.resolve_tailscale_config`, `routers/admin.py`, `templates/dashboard.html`.

## 2026-12-08 — Managed Chiaki: no on-disk session/PS5 secrets

- **What**: With `--session-server`, client wipes registered hosts / device tokens on start; refuses `AddRegisteredHost` / regist UI / console PIN save; device token kept in RAM only; secrets scrubbed on teardown and PC sleep (no offline resume with cached keys).
- **Why**: Customer PCs must never retain PS5 regist/morning/PIN or lease auth.
- **Paths**: `gui/src/settings.cpp`, `sessionserverclient.cpp`, `qmlbackend.cpp`, `main.cpp`; docs `managed-session.md`.

## 2026-12-08 — Online PyPI builds for chiaki-ps5 + one SSH password

- **What**: Dockerfiles use plain `pip install` (online). Compose `build.network: host` for session-server and ps5-capture. Push configures Docker DNS `8.8.8.8`/`1.1.1.1` on Chromebox when missing. Password asked once via paramiko.
- **Why**: Prefer live PyPI on the same `chiaki-ps5` stack; prior capture build failed on Docker DNS, not missing packages.
- **Paths**: `auto_capture/Dockerfile`, `session-server/Dockerfile`, `chiaki-stack/docker-compose.yml`, `scripts/push-chiaki-stack.ps1` / `.py`.

## 2026-12-08 — Auto install/start Tailscale on managed Chiaki launch

- **What**: `Chiaki-PS5.bat` runs `ensure-tailscale.ps1` first (winget/MSI + UAC). Chiaki managed `start()` also calls `ensureReady()` before contacting the session server, then joins with the server auth key on grant.
- **Why**: Earlier install only ran after lease grant — if the server was unreachable, Tailscale never installed. Customers should get Tailscale on first .bat launch.
- **Paths**: `scripts/ensure-tailscale.ps1`, `gui/src/tailscalecontroller.cpp`, `gui/src/sessionserverclient.cpp`, packaged launchers from `build-chiaki-share.ps1`.
- **Note**: Use `Chiaki-PS5.bat` (not bare `chiaki.exe`) so the pre-install step runs.

## 2026-12-08 — PS5 auto-capture (ActRemoteLink) → session-server

- **What**: `auto_capture/` wraps ActRemoteLink (`start` → `current`/`prepare-pin`/`pin`) as HTTP on port **18082**. Added as `ps5-capture` in stack `chiaki-ps5` (host network). Session-server can `POST /v1/admin/console/sync-from-capture`. Chiaki shows time reminders at 10/5/2/1 minutes.
- **Why**: Capture account id + PIN from PS5 automatically; customer Chiaki still gets ephemeral lease details from web server each launch (nothing permanent on client).
- **Safe only**: no `set-id` / `fake-signin` in the API.
- **Tested locally**: PS5 `192.168.1.21` loader:9021 agent:31337 — health/start/current/prepare-pin/pin OK.
- **Still needed for stream connect**: admin must keep `rp_regist_key` + morning (`rp_key`) on session-server (from a prior Chiaki registration). Capture fills host/account_id/pin.
- **Paths**: `auto_capture/server.py`, `chiaki-stack/docker-compose.yml` service `ps5-capture`, admin sync API, GUI `timeReminder`.

## 2026-12-08 — Full Windows share build bootstrap

- **What**: `scripts/build-chiaki-share.bat` / `.ps1` installs tools+deps, configures CMake, builds `chiaki.exe`, packages portable app + Chromebox zip. Calls `scripts/build-chiaki-windows-full.ps1`.
- **Why**: New machines need one script for install/config/build/package; re-runs skip existing deps.
- **Key paths**:
  - Portable: `dist/chiaki-ng-Win/` (`Chiaki-PS5.bat`, `Chiaki-PS5-OpenGL.bat`)
  - Zip: `chiaki-stack/client-files/chiaki-ng-share.zip`
  - Build exe: `build/gui/chiaki.exe`
- **Notes**: Admin preferred (LunarG Vulkan); without Admin uses vcpkg Vulkan. Shaderc resolved via GCS listing (VS2022 zip). Newer vcpkg baseline for VS 17.14. Submodules cloned when source tree lacks gitlinks. Docs: `docs/setup/share-and-deploy.md`.

## 2026-12-08 — chiaki-ps5 Portainer stack + managed sessions

- **What**: Session server (leases, admin UI, Tailscale keys) + client-dist download page under one stack `chiaki-ps5`. Chiaki GUI can use `--session-server` for ephemeral PS5 config (no local secret persistence).
- **Why**: Timed shared PS5 access; busy clients see time left; admin extend/revoke.
- **Key paths**:
  - Stack: `chiaki-stack/` → remote `/opt/chiaki-ps5`
  - Server: `session-server/` → host port **18080**
  - Client download: **18081**
  - Push: `scripts/push-chiaki-stack.bat` / `.ps1`
- **Docs**: `docs/setup/managed-session.md`, `docs/setup/share-and-deploy.md`, `chiaki-stack/README.md`


## 2026-12-11 — Pause rejoin hold (2 min)
- **What**: A paused session keeps its console reserved for the pausing customer for `PAUSE_REJOIN_GRACE_SEC` (default 120). After that the console is free for anyone; the customer keeps banked time.
- **Why**: Brief disconnects shouldn't lose the console, but an abandoned pause must not block others.
- **Key paths**: `session-server/app/services.py` (`paused_hold_remaining`, `console_busy_lease`), `app/booking.py` (availability + `session.rejoin_seconds`), `app/config.py`.
- **Docs**: `session-server/README.md` (Booking API).

# Session log

Ongoing decisions and gotchas. Newest at top. No secrets.

## 2026-12-14

- Packaged `.bat` launchers move to `tools\` from next `build-chiaki-share` so customers open `CloudPS.exe` at the zip root.
- Stuck **Needs attention / RESUME** when CloudPS is closed: Accept is useless without a waiting client. Fix: `abandon` → paused (banked kept) or revoke; sweeper after 90s without polls. Redeploy session-server to clear live stuck cards.

## 2026-12-11 (pause rejoin hold)
- Customer-reported: PS5 showed In use / Session live with nobody on it. Chromebox check: only an open, never-started prepaid order (queue wait) + admin 'purge session data' had deleted the lease; nothing was running. Deployed server predated the booking `phase` API (needs push-chiaki-stack).
- Added 2-minute rejoin hold: `PAUSE_REJOIN_GRACE_SEC` (default 120). `services.paused_hold_remaining` / `console_busy_lease` / `blocking_lease` treat a paused lease as holding its console only inside the window (owner ignored for own reconnect). After it lapses the console is free for anyone; banked time is kept.
- Booking API: `session.rejoin_seconds`; availability `blocking_seconds` includes the hold; consumed order with purged lease -> `ended` (was `completed`).
- Tests: 3 new + updated `test_pause_banks_time_and_rerequest_needs_admin` (44 pass).

## 2026-12-11 (booking session status)

- **GameVault order page contract**: GameVault shows live “time left” from `GET /v1/booking/orders/{external_order_id}` → `phase` + `session.ends_at` + `server_time` (skew-corrected countdown). Pause (customer disconnect) banks time → `paused`; customer reopening CloudPS → `reconnecting` until staff Accept; sweeper expiry → `completed`; admin Revoke → `ended`.
- **Don’t confuse with GameVault “not found” errors**: GameVault `Software order was not found` was a wrong-route UI bug, not missing prepaid rows. `prepaid_orders` live in `/var/lib/cloudps/session.db` and were intact.
- Purge (`purge-session-data`) removes leases/audit; prepaid rows stay. A `consumed` order whose lease row was purged reads as `completed` with `session: null` (by design).

## 2026-12-11

- **Release SSH preflight**: `build-chiaki-share` (Release) asks `CHROMEBOX_SSH_PASS` / prompts for password and proves paramiko login **before** bumping version / CMake / GitHub JSON. Port-22-only was not enough. Password is reused for the later Chromebox upload.
- **Download versions**: Keep **one** build only. Download page has no previous-version section. Release `KEEP_VERSIONED=1`; push must preserve `client-files/cloudps-share-*.zip` (exclude from rsync `--delete`) or a stack deploy will delete the versioned archive again.
- **Admin console redesign**: Templates only (`dashboard.html`, `login.html`). Tab state lives in URL hash + `localStorage` key `cloudps.admin.view`. Live updates come from polling `GET /v1/admin/leases` (signature diff) then swapping `[data-live]` panels from a re-fetched `/`; panels with focused/dirty inputs are never swapped. Tests look for strings "Paused leases", "Set remaining", "Pending requests", "WAITING", "Accept", "Tailscale (for CloudPS clients)" — keep them if editing the template.
- **Data isolation (booking-safe)**: Durable CloudPS state is `/var/lib/cloudps/session.db` (bind-mount), secrets stay in `/opt/cloudps/.env`. Push must never wipe either; same contract as GameXVault `/var/lib/gamexvault`. Legacy named volumes migrate once, never pruned.
- **GameVault booking ownership**: CloudPS = leases + `/v1/booking/*` + dashboard Accept link; GameVault = UPI + Cloud Admin UI + rental SKUs. `external_order_id` = GameVault `orders.id` only (not payment id). Auth failures are flat 401 `BOOKING_UNAUTHORIZED` (not nested FastAPI detail).
- **Deploy**: after shipping booking code, put `BOOKING_API_KEY` in Chromebox `/opt/cloudps` `.env` (never commit). Redeploy via `scripts/deploy-session-server.ps1` / `push-chiaki-stack.ps1`.
- **Chromebox booking live**: `push-chiaki-stack` deployed; `BOOKING_API_KEY` set on `/opt/cloudps/.env` and session-server recreated. Live smoke: availability 200, create+cancel prepaid order OK. Local handoff copy (gitignored): `.github/booking-api-key.local.txt` — put the same value in GameVault env.

## 2026-12-10

- **Release Chromebox gate**: Release mode checks Chromebox SSH first (then optional Tailscale hop); aborts before version bump/build if unreachable.
- **Stream fullscreen**: Managed CloudPS path ignored window-type → stayed windowed. Fixed to default Fullscreen + F11 / Alt+Enter / double-click. Needs client rebuild.
- **Same-PC / pause continuity (live confirmed)**: Register with same `machine_id` (or unique `label` if MAC shifts) keeps `system_username`. Paused leases bank `remaining_seconds` on the server — app update/relaunch does not clear them; reconnect re-queues the **same** lease as pending for Accept. Dashboard “Paused leases” / history rows are expected (banked or past), not a new-session bug.
- **Favicon**: `assets/Icon.png` → `/static/favicon.png` on admin login/dashboard + `/download/favicon.png`.
- **Windows File version sync**: Release now writes `CHIAKI_VERSION_*` before compile. Shipped **1.10.6** EXE reports `FileVersion=1.10.6.0` (was stuck at `1.10.1.0` while `version.txt` said 1.10.5).
- **False “integrity check” on update**: CDN `cloudps-share.zip` was truncated to ~31MB on Chromebox while `cloudps-share-1.10.4.zip` stayed full (~214MB). In-EXE updater hashed the truncated download → “Update package failed integrity check”, then continued with the old app on OK. Restored `cloudps-share.zip` from the versioned file; GitHub `packageUrl` points at `cloudps-share-1.10.4.zip`. Updater now checks `packageSizeBytes` and shows “App updated. Click OK to launch.” after a successful apply (needs rebuild to ship).
- **Release 1.10.4 live**: GitHub `ps5cloud.json` + CDN manifest SHA `42e8c17a…`, `mandatory=true`. Chromebox keeps `1.10.4` + `1.10.3` versioned zips; `versions.json` lists both.
- **GitHub push “Invalid URI” root cause**: PowerShell mangled `?ref=` in `"$apiBase?ref=$Branch"` (curl Bad hostname). Fix: `'{0}?ref={1}' -f …` + `curl.exe --url`. Do not use Invoke-RestMethod for this Contents PUT.
- **Download page previous versions**: `versions.json` lists up to 3 retained builds; index shows “Previous versions” links. Release upload writes `versions.json` + refreshes `index.html`.
- **Chromebox keeps 3 versioned zips**: Release upload prunes older `cloudps-share-X.Y.Z.zip` on Chromebox; always keeps latest 3 + current `cloudps-share.zip`.
- **Release JSON always `update.mandatory: true`**: `build-chiaki-share` Release hard-codes mandatory true; live 1.10.3 JSON updated to match.
- **Release 1.10.3 shipped to Chromebox**: SHA `8e97af3e30b84818b6b757bd94b635f1069476002507df14c6fb3eaf93c3cdb7`, size `200817714`. Public `/download/update-manifest.json` matches. Session-server redeployed (PC name + fingerprint on dashboard). GitHub raw still needs token push for `1.10.3` if not updated yet.
- **Release → GitHub JSON**: `build-chiaki-share` Release reads `.github/token.txt` (gitignored) and PUTs `ps5cloud.json` to Button-config. If the file is missing/empty, Release **creates** the stub at `.github/token.txt` and prints paste instructions (still gitignored).
- **Update logic freeze rule**: `.cursor/rules/cloudps-auto-update-freeze.mdc` — do not touch in-EXE/PS1/release update paths unless explicitly asked.
- **In-EXE auto-update**: Customers launch `CloudPS.exe`; updater runs inside the process (Qt network + tar/Expand-Archive + Win32 rename-replace), then relaunches. Also persists `sessionServerUrl` from ps5cloud.json when `--session-server` is omitted. Bat optional.
- **Auto-update root cause**: `Invoke-WebRequest` cannot download `/download/cloudps-share.zip` (~200MB) — fails/hangs, 0-byte cache. `curl.exe` / WebClient OK (~1.5MB/s, ~2.5min). Fixed updater verified 1.10.1→1.10.2. Live GitHub `update.mandatory` is currently `true`.
- **Same-session audit**: `5700x` / `cloudps-605eb6` machine_id rebind + pause/rerequest/approve worked (same lease). `Asus-ROG-Rahul` leases were **revoked** (not paused) so nothing to continue. Paused leftovers: `5700x` ~58m, `push-hop` ~43m.
- **Chromebox unreachable from this PC now**: WiFi `192.168.1.15` but `.7` SSH/18080 timeout; Tailscale **Logged out**. Public `cloudps5.knightflix.in` still works via Oracle. Cannot deploy session-server / upload 1.10.3 until Tailscale or LAN to Chromebox is back. Local Testing package `1.10.3` ready under `dist/CloudPS-Win` + `client-files/cloudps-share.zip`.
- **Release upload fix + 1.10.2**: `python -c` via PowerShell ate string quotes → SyntaxError; switched Chromebox upload to temp `.py` + env paths. Also retry zip replace when locked (stuck `push-chiaki-stack.py` held `cloudps-share.zip`). PackageOnly `-Release` exit 0; Chromebox has zip + `cloudps-share-1.10.2.zip` + `update-manifest.json`. SHA `3db78f52da00a768bc6484d4c7b1516f5ba7a0826477fec43502a68e722b27b1`.

## 2026-12-09

- **Banked time UI as hr/min/sec**: Session gate + main-view reconnect banner + admin dashboard (`hms` filter). Pause keeps `seconds_remaining` / state `paused` for display until reconnect → admin Accept.
- **build-chiaki-share Testing/Release prompt**: Y=local only; N=next version from live ps5cloud.json, Chromebox client-files upload (zip + versioned zip + manifest), print full JSON to copy. Env: `CLOUDPS_TESTING=1` / `CLOUDPS_RELEASE=1`.
- **Auto-update**: Launcher uses `ps5cloud.json` `update` block + `/download/update-manifest.json` fallback; no new stack service; Oracle `/download/` already enough. Example JSON in `docs/setup/ps5cloud.json.example`.
- **Reconnect = admin re-Accept**: Paused lease re-queues as pending with `seconds_remaining` shown to customer; Accept uses banked time + fresh PIN (no auto-resume). Deny clears banked time. Removed Add Manual Host button/F2.
- **Pause/resume + RemindDialog hide + custom extend**: Client `cleanupLease` with rem>0 sync-POSTs `/pause` (banks seconds; async was racing process exit); `/end` only when rem=0. Sweeper stale heartbeat → pause. Admin set-remaining + custom add minutes on active/paused. RemindDialogs no-op.
- **E2E double (~12:36)**: Two consecutive Accept→regist→stream→end cycles both PASS (session+login+heartbeat, no 0x80108b13, keys cleared after each end). Confirms stale-key fix.
- **Fix deployed (stale keys / 0x80108b13)**: PS5 grants omit regist/morning; lease end clears stream keys; Accept needs PIN inputs. Live verify PASS. Unit tests 21 green. Client prefers ephemeral when PIN+account present (rebuild optional; server fix is enough).
- **E2E retest (~12:21–12:30)**: First retry FAIL — grant reused stored regist/morning; session got `0x80108b13` then lease ended ~30s. Cleared `console_config.rp_regist_key/rp_key` via Chromebox sqlite. Retest: ephemeral regist + upload OK, session/ctrl login + heartbeats, lease stayed active (~15m). Stale stream keys after prior disconnect can break reconnect until cleared/re-registed.
- **E2E after build-chiaki-share + deploy-session-server (~12:05)**: OK. Pending→Accept→ephemeral regist success→session/ctrl connected→Takion/Senkusha + heartbeats. Lease stayed active (~20m rem, no early expire). Console now `has_regist_key`/`has_rp_key`. `deploy-session-server` had still targeted `/opt/chiaki-ps5` + project `chiaki-ps5` (containers still `cloudps-*`); wrapper fixed to `/opt/cloudps` + `cloudps`. Prefer `push-chiaki-stack.bat`.
- **push-chiaki-stack fixed + deployed**: Initial run timed out to `192.168.1.7` (no TS route). After Tailscale hop via haos, SSH worked; second failure was SFTP EOF uploading ~200MB client zip while also packing legacy `chiaki-ng-share.zip` into the source tarball (~200MB). Fixed probe/auto-TS, zip exclusion (pack ~1.5MB), SFTP retry+keepalive. Full push exit 0: rebuilt `cloudps-session-server` + `cloudps-ps5-capture`, recreated all three containers. Public smoke: `/health` ok, capture `loader_reachable=true` / `agent_online=true`, `/download/` 200.
- **E2E after rebuild (2026-12-09 ~11:30)**: Timezone fix confirmed — after Accept, Tailscale **IN**, TCP 9295 OK, `rem≈1194`. Lease still ends ~5s later on ephemeral regist (UDP SRC3 refused). Live `capture/v1/ps5/pin/wait` returns **500** (prepare-pin OK) — redeploy capture with PIN-hold fix + better error detail. Client `parseServerUtc` packaged in `dist/CloudPS-Win` 11:29.
- **Fix (PIN hold + route settle)**: (1) TCP wait after Tailscale join + regist retries + 12s regist timeouts. (2) Root cause of regist ICMP refuse: `send_elf_to_loader` closed on `OK PIN…END` and killed pairing window — now holds until PAIRING SUCCESS/timeout; capture publishes PIN early via callback. Rebuild CloudPS + redeploy ps5-capture/session-server required.
- **Fix (route settle)**: `waitForHostReachable(ps5, 9295)` after Tailscale join + up to 3 ephemeral regist retries before `cleanupLease`. Rebuild GUI required to validate full stream E2E.
- **E2E with PS5 online** (`cloudps5.knightflix.in`): capture health `loader_reachable=true` / `agent_online=true`; `/reachability` TCP 9295 OK (~380–430ms via Tailscale). API path green: register → pending 202 (console PS5 reserved) → admin Accept → grant 200 with host+PIN+account_id+`tskey-auth-…` (no regist/morning yet). Manual `tailscale up --auth-key` + `Test-NetConnection 192.168.1.21:9295` = **TcpTestSucceeded**. GUI `CloudPS.exe --session-server`: creates pending and gets Accept, but lease ends within ~5–8s with Tailscale still logged out / immediately cleaned — likely ephemeral PS5 regist failing right after join (no route settle wait) or elevated `tailscale up` UAC path; audit shows `lease_approve` then `lease_ended` with capture sync OK. Still no stored regist/morning on console. Change default admin password from `changeme`.
- **CloudPS rebrand**: Portainer stack/project `cloudps`, containers `cloudps-*`, remote `/opt/cloudps`, volume `cloudps-session-data` (auto-migrate from `chiaki-ps5_session-data`). Client package `CloudPS.exe` / `CloudPS.bat` / `cloudps-share.zip`. Logo `assets/LOGO.png` → session-server static + client-files + `gui/res/cloudps-logo.png`. Customer-visible strings CloudPS; device prefix `cloudps-`.
- Deployed live: containers `cloudps-session-server` / `cloudps-client-dist` / `cloudps-ps5-capture` healthy; public login/download/dashboard show CloudPS + GameXVault logo; register returns `cloudps-*`; zip at `/opt/cloudps/client-files/cloudps-share.zip`. Local `CloudPS.exe` window title/ProductName = CloudPS.
- Console availability: request assigns free+online console first; Accept blocked if offline. Dashboard Consoles table + ping via capture `/reachability`. Multi-console (`ps5` / `ps4_pro`) supported; one PS5 for now.
- `build-chiaki-share.bat` failures: (1) UAC self-elevate hid errors in a separate window / exit 1 on cancel — now skips elevate when `cmake` is on PATH, logs to `dist/build-chiaki-share-latest.log`. (2) File was saved LF-only so CMD mangled lines (`'tlocal' is not recognized`) — converted to CRLF + `.gitattributes` `*.bat text eol=crlf`. (3) Duplicate `Q_DECLARE_METATYPE(RegisteredHost)` in `sessionserverclient.cpp` vs `host.h` — removed. PackageOnly build succeeded.
- Junk cleanup: live DB had ~23 test devices / 13 leases. `scripts/purge-session-junk.ps1` deletes `devices`+`leases`+`audit_logs` via Chromebox SSH (keeps console + Tailscale settings). Also added admin `POST /v1/admin/purge-session-data` + dashboard button (needs deploy).
- Device identity: `system_username` = Tailscale hostname + dashboard id (`chiaki-xxxxxx`); `label` = PC name. New: client sends hashed MAC `machine_id` so one PC keeps one username across launches (token still RAM-only).
- E2E probe (live `cloudps5.knightflix.in`): Tailscale dashboard `mode=auth_key` + `has_auth_key`; register→pending 202→approve→grant 200 returns real `tskey-auth-…` + `ps5.host/pin/account_id`. Local `tailscale up --auth-key` joins as `chiaki-*`, accepts `192.168.1.0/24` via **haos**. **PS5 `192.168.1.21` unreachable** (no ARP; capture `loader_reachable=false` / `agent_online=false`) — stream/regist blocked until PS5 + bin loader `:9021` are up. Chromebox LAN OK; Chromebox Tailscale IP `100.103.71.87` not in peer list (subnet path is haos).
- Chiaki→PS5 Tailscale join uses **only** a stored `tskey-auth-…` from the dashboard (handed on Accept). API minting removed from the grant path. Dashboard Tailscale card is auth-key + mode only.
- Revoke any auth key that was pasted into chat; create a new reusable/ephemeral/preauthorized one in Tailscale admin.

## 2026-12-08

- Deploy cleanup: `push-chiaki-stack` now removes legacy `/opt/chiaki-session-server`, force-removes stack containers, deletes `chiaki-session-server:latest` / `chiaki-ps5-capture:latest`, prunes dangling images, `--no-cache --pull` rebuild, `up --force-recreate`. Keeps `.env` + `session-data` volume.
- **Fix for missing regist/morning:** Accept now allows Host + PSN Account-ID + Remote Play PIN only. Managed Chiaki ephemeral-registers after Tailscale join (RAM only), then uploads keys via `POST /v1/sessions/{id}/regist-keys`. Redeploy session-server + rebuild EXE required.
- Chiaki register UI fields map to capture as: **Host** → host, **PSN Account-ID** → `account_id` (base64), **Remote Play PIN** → `pin`. Live server already has those from capture. Dashboard labels updated to match.
- **Why Chiaki shows capture/503 and never gets a Tailscale auth key (live):** `POST /v1/sessions/request` fails before minting. Live server still on old capture-on-request path; console `has_regist=false` / `has_rp=false`; capture `/bundle?include_pin=true` returns 500 (step endpoints OK). Dashboard Tailscale has API key but **tailnet=`example.com`**. Client never reaches `tailscale up --auth-key` — startup only installs/starts Tailscale CLI; join happens only after HTTP 200 grant. GUI “Needs authentication” is logged-out state, not a bad key from the server.
- Pending-approve flow implemented locally (unit tests green). **Not yet deployed** — this PC is on WiFi `192.168.0.11` (no LAN to Chromebox `192.168.1.7`), local Tailscale is **Logged out**, Oracle SSH locked, so Chromebox push could not run from here.
- Live public probe: capture health/agent/current/prepare-pin/pin OK; `/capture/bundle?include_pin=true` was 500 (fixed in tree: reuse OK PIN + stepwise fallback). Console has **no regist/morning** → session request 503. Tailscale UI has API key but **tailnet=`example.com`** → auth keys cannot join; set real tailnet + Mode=Real + ACL tag.
- Customer flow: Chiaki open → pending on dashboard → admin Accept+minutes → capture PIN → mint auth key → client configures + streams.
- Public domain live: **`https://cloudps5.knightflix.in`** (Oracle Caddy → `100.103.71.87:18080` / `/download/` `:18081` / `/capture/` `:18082`). DNS A → `140.245.222.91`.
- ActRemoteLink local test needs PS5 bin loader on `:9021` first. regist/morning still admin-only.
- `build-chiaki-share.bat`: stages `dist\chiaki-ng-Win.new` + zip `.new`, then deletes old build/zip and prints absolute NEW BUILD / ZIP paths at the end of the CMD log.
- Chiaki launchers resolve session URL from Button-config `Button.json` → `chiaki.sessionServerUrl` (fallback `https://cloudps5.knightflix.in`). Server `PUBLIC_BASE_URL` stays `https://cloudps5.knightflix.in`.
- Local clone with pending push (no write access from this machine): `C:\Scripts\Button-config` commit `Add chiaki session endpoints…` — push from an account that can write `baraibrothers/Button-config`.
- Stack name is always **`chiaki-ps5`** (do not create a second stack on push).
- OpenGL is the same EXE with `--opengl`, not a second binary.
- Windows build script self-elevates via `.bat`; set `CHIAKI_NO_ELEVATE=1` to skip UAC.
- Re-package only: `scripts\build-chiaki-share.bat -PackageOnly`.
- Stack builds are **online-only** (pip → PyPI). Compose `build.network: host` + Docker daemon DNS on Chromebox. Do not rely on `wheels/` for deploy.
- Tailscale for Chiaki: paste **auth key** `tskey-auth-…` in admin UI (or `TAILSCALE_AUTH_KEY` in `.env`); server hands that key to Chiaki on Accept. API token optional. Dashboard overrides `.env`.
- Managed Chiaki disconnects Tailscale on lease expiry/revoke/app quit; reconnects only after a new lease grant.
- `deploy-session-server.bat` forwards to `push-chiaki-stack` (`/opt/chiaki-ps5`). Do not deploy a second compose under `/opt/chiaki-session-server` — it conflicts on container name `chiaki-session-server`.
- `push-chiaki-stack.ps1`: SSH BatchMode probe must not use `$ErrorActionPreference=Stop` on stderr (was aborting before password prompt). Push also `docker rm -f` fixed-name containers before recreate.
- `push-chiaki-stack.ps1` asks for SSH password **once** (then paramiko), or uses key auth / `$env:CHROMEBOX_SSH_PASS`.
- ActRemoteLink files live in `auto_capture/` (agent + pin ELFs + sender). PS5 LAN IP **192.168.1.21**; capture API **:18082**.
- Current PS5 user during test: slot 3 `Soul_Reaper` (do not run set-id on slot 1 / User1).
- `ps5-capture` needs host networking on Chromebox to reach PS5 :9021/:31337.
- Customer flow: Chiaki → session-server lease → ephemeral PS5 details → stream; reminders at 10/5/2/1 min.
- Managed mode: **no** Chiaki.conf storage of PS5 keys, PIN, lease, or device token (URL only). Rebuild client EXE after this change for share zip.
- Managed launch auto-installs/starts Tailscale (Windows) then joins with server auth key; UAC may appear once.
- `build-chiaki-share.bat` elevation: do not pass empty `-ArgumentList` to Start-Process (fails). Fixed 2026-12-08. Use `CHIAKI_NO_ELEVATE=1` to skip UAC when tools already installed.
- Portable package must include `event_core.dll` (libevent), plus `lcms2-2.dll` / `vulkan-1.dll` for libplacebo. Packaging script now copies these and verifies with dumpbin.

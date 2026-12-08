# Session log

Ongoing decisions and gotchas. Newest at top. No secrets.

## 2026-12-09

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

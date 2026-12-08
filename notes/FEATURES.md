# Feature log

Append new entries at the top. Do not put secrets here.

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

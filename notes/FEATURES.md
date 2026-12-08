# Feature log

Append new entries at the top. Do not put secrets here.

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

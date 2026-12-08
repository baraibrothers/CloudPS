# Session log

Ongoing decisions and gotchas. Newest at top. No secrets.

## 2026-12-08

- Stack name is always **`chiaki-ps5`** (do not create a second stack on push).
- Default session URL for packaged launchers: `http://192.168.1.7:18080`.
- OpenGL is the same EXE with `--opengl`, not a second binary.
- Windows build script self-elevates via `.bat`; set `CHIAKI_NO_ELEVATE=1` to skip UAC.
- Re-package only: `scripts\build-chiaki-share.bat -PackageOnly`.
- Stack builds are **online-only** (pip → PyPI). Compose `build.network: host` + Docker daemon DNS on Chromebox. Do not rely on `wheels/` for deploy.
- Tailscale for Chiaki: paste **API access token** in admin UI (or `.env`); server mints ephemeral `tskey-auth-…` per lease. Dashboard overrides `.env`.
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

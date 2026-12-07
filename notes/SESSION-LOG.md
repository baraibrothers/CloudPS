# Session log

Ongoing decisions and gotchas. Newest at top. No secrets.

## 2026-12-08

- Stack name is always **`chiaki-ps5`** (do not create a second stack on push).
- Default session URL for packaged launchers: `http://192.168.1.7:18080`.
- OpenGL is the same EXE with `--opengl`, not a second binary.
- Windows build script self-elevates via `.bat`; set `CHIAKI_NO_ELEVATE=1` to skip UAC.
- Re-package only: `scripts\build-chiaki-share.bat -PackageOnly`.
- Chromebox Docker may need offline wheels (`scripts\prepare-session-server-wheels.bat`) when DNS is broken.
- ActRemoteLink files live in `auto_capture/` (agent + pin ELFs + sender). PS5 LAN IP **192.168.1.21**; capture API **:18082**.
- Current PS5 user during test: slot 3 `Soul_Reaper` (do not run set-id on slot 1 / User1).
- `ps5-capture` needs host networking on Chromebox to reach PS5 :9021/:31337.
- Customer flow: Chiaki → session-server lease → ephemeral PS5 details → stream; reminders at 10/5/2/1 min.
- Managed launch auto-installs/starts Tailscale (Windows) then joins with server auth key; UAC may appear once.
- `build-chiaki-share.bat` elevation: do not pass empty `-ArgumentList` to Start-Process (fails). Fixed 2026-12-08. Use `CHIAKI_NO_ELEVATE=1` to skip UAC when tools already installed.
- Portable package must include `event_core.dll` (libevent), plus `lcms2-2.dll` / `vulkan-1.dll` for libplacebo. Packaging script now copies these and verifies with dumpbin.

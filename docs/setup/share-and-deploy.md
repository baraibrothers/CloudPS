# Build shareable CloudPS EXE + push Chromebox stack

Everything for this PS5 job runs under **one Portainer stack**: `cloudps`.

## Containers in the stack

| Service | URL | Purpose |
|---|---|---|
| `session-server` | http://192.168.1.7:18080 | Leases, admin, Tailscale keys |
| `client-dist` | http://192.168.1.7:18081 | Download page + `cloudps-share.zip` |
| `ps5-capture` | http://192.168.1.7:18082 | ActRemoteLink auto-capture |

Public: `https://cloudps5.knightflix.in` (+ `/download/`, `/capture/`).

## 1. Build + package the Windows app to share

`scripts\build-chiaki-share.bat` does **install + configure + build + package** end-to-end (first run can take a long time):

1. Installs VS 2022 Build Tools (C++), CMake, Ninja, LLVM, Vulkan (LunarG if Admin, else vcpkg), Qt via aqt, FFmpeg, sdl2-compat, shaderc, SPIRV-Cross, vcpkg deps, libplacebo  
2. Configures CMake (Ninja/clang-cl) and builds `CloudPS.exe` (CMake target still `chiaki`)  
3. Packages `dist\CloudPS-Win\` with managed-session launchers + zip for Chromebox  

The `.bat` self-elevates for tool installs when possible. Without Admin it still builds using portable Ninja + vcpkg Vulkan. Set `CHIAKI_NO_ELEVATE=1` to skip the UAC prompt. Set `CHIAKI_NO_PAUSE=1` to skip the end pause (CI/scripts).

```bat
scripts\build-chiaki-share.bat
```

Package-only (existing `build\gui\CloudPS.exe`):

```bat
scripts\build-chiaki-share.bat -PackageOnly
```

```powershell
.\scripts\build-chiaki-share.ps1
.\scripts\build-chiaki-share.ps1 -PackageOnly
.\scripts\build-chiaki-windows-full.ps1   # install/configure/build only (no zip)
```

Outputs:

- `dist\CloudPS-Win\` — portable folder; launch `CloudPS.exe` (optional helpers in `tools\CloudPS.bat` / `tools\CloudPS-OpenGL.bat`)
- `chiaki-stack\client-files\cloudps-share.zip` — uploaded with the stack for others to download

## 2. Push stack to Chromebox (same stack every time)

```powershell
# package client + push (SSH key) — Docker builds install from PyPI online
.\scripts\push-chiaki-stack.ps1 -BuildClient

# or password once for this shell only:
$env:CHROMEBOX_SSH_PASS = '***'
.\scripts\push-chiaki-stack.ps1 -BuildClient
Remove-Item Env:CHROMEBOX_SSH_PASS
```

One-shot from repo root (build share zip, then push stack):

```bat
build-and-push-chiaki.bat
```

Remote layout:

- Code: `/opt/cloudps` (safe to replace)
- Durable SQLite: `/var/lib/cloudps/session.db` (leases + prepaid GameVault booking queue — **never wiped by push**)
- Secrets: `/opt/cloudps/.env` (create once; push never overwrites; includes `BOOKING_API_KEY`)

Compose project / Portainer stack name: **`cloudps`**

Re-running the push updates containers **in the same stack** (does not create a second stack). First push after the bind-mount change migrates legacy named volumes (`cloudps-session-data` / `chiaki-ps5_session-data`) into `/var/lib/cloudps` when `session.db` is missing. Never `compose down -v` or volume-prune.

## 3. What other PCs download

Open **http://192.168.1.7:18081/** (or `https://cloudps5.knightflix.in/download/`) → download zip → run **`CloudPS.exe`**. OpenGL / PowerShell helper path: `tools\CloudPS-OpenGL.bat`.

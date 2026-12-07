# Build shareable Chiaki EXE + push Chromebox stack

Everything for this PS5 job runs under **one Portainer stack**: `chiaki-ps5`.

## Containers in the stack

| Service | URL | Purpose |
|---|---|---|
| `session-server` | http://192.168.1.7:18080 | Leases, admin, Tailscale keys |
| `client-dist` | http://192.168.1.7:18081 | Download page + `chiaki-ng-share.zip` |

## 1. Build + package the Windows app to share

`scripts\build-chiaki-share.bat` does **install + configure + build + package** end-to-end (first run can take a long time):

1. Installs VS 2022 Build Tools (C++), CMake, Ninja, LLVM, Vulkan (LunarG if Admin, else vcpkg), Qt via aqt, FFmpeg, sdl2-compat, shaderc, SPIRV-Cross, vcpkg deps, libplacebo  
2. Configures CMake (Ninja/clang-cl) and builds `chiaki.exe`  
3. Packages `dist\chiaki-ng-Win\` with managed-session launchers + zip for Chromebox  

The `.bat` self-elevates for tool installs when possible. Without Admin it still builds using portable Ninja + vcpkg Vulkan. Set `CHIAKI_NO_ELEVATE=1` to skip the UAC prompt. Set `CHIAKI_NO_PAUSE=1` to skip the end pause (CI/scripts).

```bat
scripts\build-chiaki-share.bat
```

Package-only (existing `build\gui\chiaki.exe`):

```bat
scripts\build-chiaki-share.bat -PackageOnly
```

```powershell
.\scripts\build-chiaki-share.ps1
.\scripts\build-chiaki-share.ps1 -PackageOnly
.\scripts\build-chiaki-windows-full.ps1   # install/configure/build only (no zip)
```

Outputs:

- `dist\chiaki-ng-Win\` — portable folder with `Chiaki-PS5.bat` / `Chiaki-PS5-OpenGL.bat`
- `chiaki-stack\client-files\chiaki-ng-share.zip` — uploaded with the stack for others to download

## 2. Push stack to Chromebox (same stack every time)

```bat
scripts\prepare-session-server-wheels.bat
scripts\push-chiaki-stack.bat -PrepareWheels -BuildClient
```

```powershell
# optional: refresh offline pip wheels for Docker builds without DNS
.\scripts\prepare-session-server-wheels.ps1

# package client + push (SSH key)
.\scripts\push-chiaki-stack.ps1 -PrepareWheels -BuildClient

# or password for this shell only:
$env:CHROMEBOX_SSH_PASS = '***'
.\scripts\push-chiaki-stack.ps1 -PrepareWheels -BuildClient
Remove-Item Env:CHROMEBOX_SSH_PASS
```

One-shot from repo root (build share zip, then push stack):

```bat
build-and-push-chiaki.bat
```

Remote layout: `/opt/chiaki-ps5`  
Compose project / Portainer stack name: **`chiaki-ps5`**

Re-running the push updates containers **in the same stack** (does not create a second stack).

## 3. What other PCs download

Open **http://192.168.1.7:18081/** → download zip → run `Chiaki-PS5.bat` or `Chiaki-PS5-OpenGL.bat`.

<#
.SYNOPSIS
  Install tools/deps (if needed), build chiaki-ng, and package a shareable Windows portable app.

.DESCRIPTION
  Default behavior:
    1) Run scripts/build-chiaki-windows-full.ps1 (tools + deps + cmake build)
    2) Package dist/CloudPS-Win with Qt/runtime DLLs + CloudPS launchers
    3) Write chiaki-stack/client-files/cloudps-share.zip for Chromebox download page

  Use -PackageOnly to skip the full bootstrap/build and only package an existing exe.
#>
[CmdletBinding()]
param(
    [string]$SessionServerUrl = "https://cloudps5.knightflix.in",
    [string]$ConfigUrl = "https://raw.githubusercontent.com/baraibrothers/Button-config/main/Button.json",
    [string]$BuildDir = "",
    [string]$OutDir = "",
    [switch]$PackageOnly,
    [switch]$SkipToolInstall,
    [switch]$SkipDeps,
    [switch]$CleanBuild,
    [switch]$SkipZip,
    [switch]$StaticSessionUrl
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $BuildDir) { $BuildDir = Join-Path $RepoRoot "build" }
if (-not $OutDir) { $OutDir = Join-Path $RepoRoot "dist\CloudPS-Win" }

$ClientFiles = Join-Path $RepoRoot "chiaki-stack\client-files"
$ShareZip = Join-Path $ClientFiles "cloudps-share.zip"
$DepFolder = Join-Path $RepoRoot "deps"
$VcpkgBin = Join-Path $BuildDir "vcpkg_installed\x64-windows\bin"

# Always capture a transcript so UAC-elevated windows (or Cursor) still leave a readable log.
$ChiakiShareLog = $env:CHIAKI_SHARE_LOG
if (-not $ChiakiShareLog) {
    $ChiakiShareLog = Join-Path $RepoRoot "dist\build-chiaki-share-latest.log"
}
New-Item -ItemType Directory -Force -Path (Split-Path $ChiakiShareLog -Parent) | Out-Null
try {
    Start-Transcript -Path $ChiakiShareLog -Force | Out-Null
} catch {
    Write-Warning "Could not start transcript at $ChiakiShareLog : $($_.Exception.Message)"
}
trap {
    Write-Host "BUILD FAILED: $_" -ForegroundColor Red
    try { Stop-Transcript | Out-Null } catch { }
    break
}

Write-Host "Repo: $RepoRoot"
Write-Host "BuildDir: $BuildDir"
Write-Host "OutDir: $OutDir"
Write-Host "Log: $ChiakiShareLog"
if ($StaticSessionUrl) {
    Write-Host "Session server (static): $SessionServerUrl"
} else {
    Write-Host "Session server: dynamic from $ConfigUrl (fallback $SessionServerUrl)"
}

function Find-ChiakiExe {
    $candidates = @(
        (Join-Path $BuildDir "gui\CloudPS.exe"),
        (Join-Path $BuildDir "gui\Release\CloudPS.exe"),
        (Join-Path $BuildDir "gui\Debug\CloudPS.exe"),
        (Join-Path $BuildDir "gui\chiaki.exe"),
        (Join-Path $BuildDir "gui\Release\chiaki.exe"),
        (Join-Path $BuildDir "gui\Debug\chiaki.exe"),
        (Join-Path $RepoRoot "chiaki-ng-Win\chiaki.exe"),
        (Join-Path $OutDir "CloudPS.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return (Resolve-Path $c).Path }
    }
    return $null
}

function Copy-Glob([string]$Pattern, [string]$Dest) {
    $items = @(Get-ChildItem -Path $Pattern -ErrorAction SilentlyContinue)
    foreach ($i in $items) {
        Copy-Item $i.FullName $Dest -Force
        Write-Host "  + $($i.Name)"
    }
}

# ---- build ----
if (-not $PackageOnly) {
    $full = Join-Path $PSScriptRoot "build-chiaki-windows-full.ps1"
    Write-Host ""
    Write-Host "Running full Windows bootstrap + build..." -ForegroundColor Cyan
    # Hashtable splat so switches bind by name (string "@('-SkipDeps')" can become $QtVersion).
    $fullArgs = @{
        SkipToolInstall = [bool]$SkipToolInstall
        SkipDeps        = [bool]$SkipDeps
        CleanBuild      = [bool]$CleanBuild
    }
    & $full @fullArgs
    if (-not (Find-ChiakiExe)) { throw "Full build did not produce CloudPS.exe" }
} elseif (-not (Test-Path (Join-Path $BuildDir "CMakeCache.txt"))) {
    Write-Warning "PackageOnly set and no CMake cache; packaging existing exe if present."
} else {
    Write-Host "Building CloudPS (CMake target chiaki)..."
    & cmake --build $BuildDir --config Release --target chiaki
    if ($LASTEXITCODE -ne 0) { throw "cmake --build failed" }
}

$Exe = Find-ChiakiExe
if (-not $Exe) {
    throw "No CloudPS.exe found after build. See errors from build-chiaki-windows-full.ps1 above."
}

# ---- package ----
# Stage into OutDir.new so the previous portable folder stays until the new
# package + zip both succeed; then swap and delete the old build.
Write-Host ""
Write-Host "Packaging shareable portable app from $Exe" -ForegroundColor Cyan
$OutDirFinal = $OutDir
$OutDir = "$OutDirFinal.new"
$HadOldBuild = Test-Path $OutDirFinal

# Unlock package dirs if a previous chiaki.exe is still running
Get-Process -Name "chiaki","Chiaki","CloudPS" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
if (Test-Path $OutDir) {
    try {
        Remove-Item -Recurse -Force $OutDir -ErrorAction Stop
    } catch {
        Write-Warning "Could not clear staging OutDir (file in use). Retrying..."
        Start-Sleep -Seconds 2
        Get-Process -Name "chiaki","Chiaki","CloudPS" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        cmd /c "rmdir /s /q `"$OutDir`""
        if (Test-Path $OutDir) { throw "Cannot clear $OutDir — close CloudPS.exe / Explorer windows using that folder and retry." }
    }
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item $Exe (Join-Path $OutDir "CloudPS.exe")

$steamDllCandidates = @(
    (Join-Path $BuildDir "third-party\cpp-steam-tools\cpp-steam-tools.dll"),
    (Join-Path $BuildDir "third-party\cpp-steam-tools\Release\cpp-steam-tools.dll")
)
foreach ($steamDll in $steamDllCandidates) {
    if (Test-Path $steamDll) {
        Copy-Item $steamDll $OutDir -Force
        Write-Host "Copied cpp-steam-tools.dll"
        break
    }
}

# Ensure qtwebengine import qml exists for deploy
$qmlImport = Join-Path $RepoRoot "gui\src\qml\qtwebengine_import.qml"
$qmlImportSrc = Join-Path $RepoRoot "scripts\qtwebengine_import.qml"
if ((Test-Path $qmlImportSrc) -and -not (Test-Path $qmlImport)) {
    Copy-Item $qmlImportSrc $qmlImport -Force
}

$windeploy = Get-Command windeployqt.exe -ErrorAction SilentlyContinue
if (-not $windeploy) {
    $qtCandidates = @(
        "$env:LOCALAPPDATA\Qt\6.8.3\msvc2022_64\bin\windeployqt.exe",
        "$env:LOCALAPPDATA\Qt\6.7.3\msvc2022_64\bin\windeployqt.exe",
        "C:\Qt\6.8.3\msvc2022_64\bin\windeployqt.exe",
        "C:\Qt\6.7.3\msvc2022_64\bin\windeployqt.exe",
        "C:\Qt\6.6.3\msvc2019_64\bin\windeployqt.exe"
    )
    if ($env:QTDIR) { $qtCandidates = @((Join-Path $env:QTDIR "bin\windeployqt.exe")) + $qtCandidates }
    # Prefer the Qt that linked this chiaki.exe (from build include path / dumpbin path hints)
    $localQt = Get-ChildItem "$env:LOCALAPPDATA\Qt" -Recurse -Filter "windeployqt.exe" -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match 'msvc2022_64\\bin\\windeployqt\.exe$' } |
        Select-Object -First 3 -ExpandProperty FullName
    if ($localQt) { $qtCandidates = @($localQt) + $qtCandidates }
    foreach ($p in $qtCandidates) {
        if ($p -and (Test-Path $p)) { $windeploy = Get-Item $p; break }
    }
}
if ($windeploy) {
    $qmlDir = Join-Path $RepoRoot "gui\src\qml"
    $wd = if ($windeploy.Source) { $windeploy.Source } else { $windeploy.FullName }
    Write-Host "Running windeployqt: $wd"
    & $wd --no-translations --qmldir=$qmlDir --release (Join-Path $OutDir "CloudPS.exe")
    if ($LASTEXITCODE -ne 0) { throw "windeployqt failed with exit $LASTEXITCODE" }
} else {
    throw "windeployqt.exe not found — cannot build a portable package (looked under LOCALAPPDATA\Qt and C:\Qt)."
}

Write-Host "Copying runtime DLLs..."
if (Test-Path $VcpkgBin) {
    foreach ($name in @(
        "hidapi.dll", "fftw3.dll", "opus.dll", "libspeexdsp.dll",
        "miniupnpc.dll", "json-c.dll",
        # libevent (chiaki links event_core.dll directly)
        "event_core.dll", "event.dll", "event_extra.dll",
        # vulkan loader used by libplacebo
        "vulkan-1.dll"
    )) {
        $p = Join-Path $VcpkgBin $name
        if (Test-Path $p) { Copy-Item $p $OutDir -Force; Write-Host "  + $name" }
    }
    Copy-Glob (Join-Path $VcpkgBin "libcrypto-*-x64.dll") $OutDir
    Copy-Glob (Join-Path $VcpkgBin "libssl-*-x64.dll") $OutDir
    Copy-Glob (Join-Path $VcpkgBin "lcms2*.dll") $OutDir
}
$depBin = Join-Path $DepFolder "bin"
if (Test-Path $depBin) {
    foreach ($pat in @(
        "SDL2.dll", "SDL3.dll", "shaderc_shared.dll", "spirv-cross-c-shared.dll",
        "swresample-*.dll", "avcodec-*.dll", "avutil-*.dll", "avformat-*.dll", "libplacebo-*.dll",
        "vulkan-1.dll", "lcms2*.dll"
    )) {
        Copy-Glob (Join-Path $depBin $pat) $OutDir
    }
}

# Fail packaging if chiaki.exe still misses a non-system dependency we can find in vcpkg/deps
$dumpbin = Get-ChildItem "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2022" -Recurse -Filter dumpbin.exe -ErrorAction SilentlyContinue |
    Select-Object -First 1 -ExpandProperty FullName
if ($dumpbin) {
    $depText = & $dumpbin /DEPENDENTS (Join-Path $OutDir "CloudPS.exe") 2>$null | Out-String
    $needed = [regex]::Matches($depText, '(?m)^\s+([A-Za-z0-9_\-]+\.dll)\s*$') | ForEach-Object { $_.Groups[1].Value }
    $systemish = @(
        'KERNEL32.dll','USER32.dll','GDI32.dll','ADVAPI32.dll','SHELL32.dll','ole32.dll','OLEAUT32.dll',
        'WS2_32.dll','WSOCK32.dll','IPHLPAPI.DLL','CRYPT32.dll','bcrypt.dll','VERSION.dll','SHLWAPI.dll',
        'MSVCP140.dll','VCRUNTIME140.dll','VCRUNTIME140_1.dll','SETUPAPI.dll','WINMM.dll','IMM32.dll',
        'COMDLG32.dll','COMCTL32.dll','dwmapi.dll','UxTheme.dll','ntdll.dll','PSAPI.DLL'
    )
    $missing = @()
    foreach ($d in $needed) {
        if ($d -like 'api-ms-win-*') { continue }
        if ($systemish -contains $d) { continue }
        if (-not (Test-Path (Join-Path $OutDir $d))) { $missing += $d }
    }
    if ($missing.Count -gt 0) {
        Write-Warning ("Portable package still missing DLLs: " + ($missing -join ', '))
        foreach ($d in $missing) {
            $found = @(
                (Join-Path $VcpkgBin $d),
                (Join-Path $depBin $d),
                (Join-Path $BuildDir $d),
                (Join-Path (Split-Path $wd -Parent) $d)
            ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
            if ($found) {
                Copy-Item $found $OutDir -Force
                Write-Host "  + repaired $d from $found"
            }
        }
        $still = @($missing | Where-Object { -not (Test-Path (Join-Path $OutDir $_)) })
        if ($still.Count -gt 0) {
            throw ("Portable package missing required DLLs after deploy/repair: " + ($still -join ', '))
        }
    }
}

if (-not (Test-Path (Join-Path $OutDir "Qt6Core.dll"))) {
    throw "Packaging incomplete: Qt6Core.dll missing from $OutDir (windeployqt did not run correctly)."
}

# Ship Tailscale bootstrap + remote config resolver next to the EXE
$ensureTsSrc = Join-Path $PSScriptRoot "ensure-tailscale.ps1"
if (Test-Path $ensureTsSrc) {
    Copy-Item $ensureTsSrc (Join-Path $OutDir "ensure-tailscale.ps1") -Force
}
$resolveCfgSrc = Join-Path $PSScriptRoot "resolve-chiaki-config.ps1"
if (Test-Path $resolveCfgSrc) {
    Copy-Item $resolveCfgSrc (Join-Path $OutDir "resolve-chiaki-config.ps1") -Force
}

if ($StaticSessionUrl) {
    $launcherNormal = @"
@echo off
setlocal
cd /d "%~dp0"
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
start "" "%~dp0CloudPS.exe" --session-server "$SessionServerUrl" %*
"@
    $launcherGl = @"
@echo off
setlocal
cd /d "%~dp0"
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
start "" "%~dp0CloudPS.exe" --opengl --session-server "$SessionServerUrl" %*
"@
    $readmeSessionLine = "Session server (static): $SessionServerUrl"
} else {
    # Dynamic: fetch session URL from shared Button.json at launch
    # Write URL to a temp file (avoids cmd `for /f` backticks, which PowerShell here-strings eat).
    $launcherNormal = @"
@echo off
setlocal
cd /d "%~dp0"
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
echo Resolving session server from remote config...
set "SESSION_URL_FILE=%TEMP%\chiaki-session-url.txt"
del /q "%SESSION_URL_FILE%" 2>nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0resolve-chiaki-config.ps1" -ConfigUrl "$ConfigUrl" -FallbackUrl "$SessionServerUrl" -OutFile "%SESSION_URL_FILE%"
if errorlevel 1 (
  echo Failed to resolve session server URL.
  pause
  exit /b 1
)
set /p SESSION_URL=<"%SESSION_URL_FILE%"
del /q "%SESSION_URL_FILE%" 2>nul
if not defined SESSION_URL (
  echo Failed to resolve session server URL.
  pause
  exit /b 1
)
echo Session server: %SESSION_URL%
start "" "%~dp0CloudPS.exe" --session-server "%SESSION_URL%" %*
"@
    $launcherGl = @"
@echo off
setlocal
cd /d "%~dp0"
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
echo Resolving session server from remote config...
set "SESSION_URL_FILE=%TEMP%\chiaki-session-url.txt"
del /q "%SESSION_URL_FILE%" 2>nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0resolve-chiaki-config.ps1" -ConfigUrl "$ConfigUrl" -FallbackUrl "$SessionServerUrl" -OutFile "%SESSION_URL_FILE%"
if errorlevel 1 (
  echo Failed to resolve session server URL.
  pause
  exit /b 1
)
set /p SESSION_URL=<"%SESSION_URL_FILE%"
del /q "%SESSION_URL_FILE%" 2>nul
if not defined SESSION_URL (
  echo Failed to resolve session server URL.
  pause
  exit /b 1
)
echo Session server: %SESSION_URL%
start "" "%~dp0CloudPS.exe" --opengl --session-server "%SESSION_URL%" %*
"@
    $readmeSessionLine = @"
Session server: resolved at launch from
  $ConfigUrl
Fallback if offline: $SessionServerUrl
"@
}

Set-Content -Path (Join-Path $OutDir "CloudPS.bat") -Value $launcherNormal -Encoding ASCII
Set-Content -Path (Join-Path $OutDir "CloudPS-OpenGL.bat") -Value $launcherGl -Encoding ASCII

$readme = @"
CloudPS managed PlayStation client
============================
$readmeSessionLine

Launch (use the .bat, not CloudPS.exe alone):
  CloudPS.bat           (default / Vulkan)
  CloudPS-OpenGL.bat    (OpenGL)

On first launch the .bat installs/starts Tailscale if needed (UAC may appear),
resolves the session server URL from the shared Knightflix config JSON,
then CloudPS joins with an auth key from the session server.

Edit chiaki.sessionServerUrl in Button.json to change the endpoint without
rebuilding this client.
"@
Set-Content -Path (Join-Path $OutDir "README.txt") -Value $readme -Encoding UTF8

New-Item -ItemType Directory -Force -Path $ClientFiles | Out-Null
# Compress-Archive requires a .zip extension on the destination path
$ZipStaged = Join-Path $ClientFiles "cloudps-share.new.zip"
if (-not $SkipZip) {
    if (Test-Path $ZipStaged) { Remove-Item -Force $ZipStaged }
    Compress-Archive -Path (Join-Path $OutDir "*") -DestinationPath $ZipStaged -Force
    Write-Host "Staged zip: $ZipStaged"
}

# New package is complete — replace old portable folder, then old zip
function Remove-TreeForced([string]$Path) {
    if (-not (Test-Path $Path)) { return }
    try {
        Remove-Item -Recurse -Force $Path -ErrorAction Stop
    } catch {
        Get-Process -Name "chiaki","Chiaki" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
        cmd /c "rmdir /s /q `"$Path`""
        if (Test-Path $Path) { throw "Cannot remove old build at $Path — close Explorer/chiaki using that folder and retry." }
    }
}

if ($HadOldBuild) {
    Write-Host "Removing old build: $OutDirFinal"
    Remove-TreeForced $OutDirFinal
    Write-Host "Old build deleted."
}
Rename-Item -Path $OutDir -NewName (Split-Path $OutDirFinal -Leaf)
$OutDir = $OutDirFinal

if (-not $SkipZip) {
    if (Test-Path $ShareZip) {
        Write-Host "Removing old zip: $ShareZip"
        Remove-Item -Force $ShareZip
        Write-Host "Old zip deleted."
    }
    Rename-Item -Path $ZipStaged -NewName (Split-Path $ShareZip -Leaf)
    Write-Host "Wrote $ShareZip"
}

$OutDirAbs = (Resolve-Path $OutDir).Path
$ShareZipAbs = if (-not $SkipZip -and (Test-Path $ShareZip)) { (Resolve-Path $ShareZip).Path } else { $ShareZip }
$marker = Join-Path $RepoRoot "dist\last-chiaki-share-locations.txt"
New-Item -ItemType Directory -Force -Path (Split-Path $marker -Parent) | Out-Null
@(
    "NEW_BUILD=$OutDirAbs"
    "ZIP=$ShareZipAbs"
) | Set-Content -Path $marker -Encoding ASCII

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host " NEW BUILD LOCATION:" -ForegroundColor Green
Write-Host "   $OutDirAbs" -ForegroundColor Yellow
if (-not $SkipZip) {
    Write-Host " ZIP LOCATION:" -ForegroundColor Green
    Write-Host "   $ShareZipAbs" -ForegroundColor Yellow
}
Write-Host "============================================================" -ForegroundColor Green
Write-Host "Next: scripts\push-chiaki-stack.bat"
Write-Host "Log: $ChiakiShareLog"
try { Stop-Transcript | Out-Null } catch { }

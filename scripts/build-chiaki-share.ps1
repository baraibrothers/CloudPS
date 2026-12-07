<#
.SYNOPSIS
  Install tools/deps (if needed), build chiaki-ng, and package a shareable Windows portable app.

.DESCRIPTION
  Default behavior:
    1) Run scripts/build-chiaki-windows-full.ps1 (tools + deps + cmake build)
    2) Package dist/chiaki-ng-Win with Qt/runtime DLLs + managed-session launchers
    3) Write chiaki-stack/client-files/chiaki-ng-share.zip for Chromebox download page

  Use -PackageOnly to skip the full bootstrap/build and only package an existing exe.
#>
[CmdletBinding()]
param(
    [string]$SessionServerUrl = "http://192.168.1.7:18080",
    [string]$BuildDir = "",
    [string]$OutDir = "",
    [switch]$PackageOnly,
    [switch]$SkipToolInstall,
    [switch]$SkipDeps,
    [switch]$CleanBuild,
    [switch]$SkipZip
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $BuildDir) { $BuildDir = Join-Path $RepoRoot "build" }
if (-not $OutDir) { $OutDir = Join-Path $RepoRoot "dist\chiaki-ng-Win" }

$ClientFiles = Join-Path $RepoRoot "chiaki-stack\client-files"
$ShareZip = Join-Path $ClientFiles "chiaki-ng-share.zip"
$DepFolder = Join-Path $RepoRoot "deps"
$VcpkgBin = Join-Path $BuildDir "vcpkg_installed\x64-windows\bin"

Write-Host "Repo: $RepoRoot"
Write-Host "BuildDir: $BuildDir"
Write-Host "OutDir: $OutDir"
Write-Host "Session server: $SessionServerUrl"

function Find-ChiakiExe {
    $candidates = @(
        (Join-Path $BuildDir "gui\chiaki.exe"),
        (Join-Path $BuildDir "gui\Release\chiaki.exe"),
        (Join-Path $BuildDir "gui\Debug\chiaki.exe"),
        (Join-Path $RepoRoot "chiaki-ng-Win\chiaki.exe"),
        (Join-Path $OutDir "chiaki.exe")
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
    if (-not (Find-ChiakiExe)) { throw "Full build did not produce chiaki.exe" }
} elseif (-not (Test-Path (Join-Path $BuildDir "CMakeCache.txt"))) {
    Write-Warning "PackageOnly set and no CMake cache; packaging existing exe if present."
} else {
    Write-Host "Building target chiaki (existing CMake tree)..."
    & cmake --build $BuildDir --config Release --target chiaki
    if ($LASTEXITCODE -ne 0) { throw "cmake --build failed" }
}

$Exe = Find-ChiakiExe
if (-not $Exe) {
    throw "No chiaki.exe found after build. See errors from build-chiaki-windows-full.ps1 above."
}

# ---- package ----
Write-Host ""
Write-Host "Packaging shareable portable app from $Exe" -ForegroundColor Cyan
# Unlock package dir if a previous chiaki.exe is still running
Get-Process -Name "chiaki","Chiaki" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
if (Test-Path $OutDir) {
    try {
        Remove-Item -Recurse -Force $OutDir -ErrorAction Stop
    } catch {
        Write-Warning "Could not clear OutDir (file in use). Retrying..."
        Start-Sleep -Seconds 2
        Get-Process -Name "chiaki","Chiaki" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        cmd /c "rmdir /s /q `"$OutDir`""
        if (Test-Path $OutDir) { throw "Cannot clear $OutDir — close chiaki.exe / Explorer windows using that folder and retry." }
    }
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item $Exe (Join-Path $OutDir "chiaki.exe")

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
        "C:\Qt\6.8.3\msvc2022_64\bin\windeployqt.exe",
        "C:\Qt\6.7.3\msvc2022_64\bin\windeployqt.exe",
        "C:\Qt\6.6.3\msvc2019_64\bin\windeployqt.exe"
    )
    if ($env:QTDIR) { $qtCandidates = @((Join-Path $env:QTDIR "bin\windeployqt.exe")) + $qtCandidates }
    foreach ($p in $qtCandidates) {
        if (Test-Path $p) { $windeploy = Get-Item $p; break }
    }
}
if ($windeploy) {
    $qmlDir = Join-Path $RepoRoot "gui\src\qml"
    $wd = if ($windeploy.Source) { $windeploy.Source } else { $windeploy.FullName }
    Write-Host "Running windeployqt: $wd"
    & $wd --no-translations --qmldir=$qmlDir --release (Join-Path $OutDir "chiaki.exe")
    if ($LASTEXITCODE -ne 0) { Write-Warning "windeployqt returned $LASTEXITCODE" }
} else {
    Write-Warning "windeployqt.exe not found — portable app may miss Qt DLLs."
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
    $depText = & $dumpbin /DEPENDENTS (Join-Path $OutDir "chiaki.exe") 2>$null | Out-String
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
                (Join-Path $BuildDir $d)
            ) | Where-Object { Test-Path $_ } | Select-Object -First 1
            if ($found) {
                Copy-Item $found $OutDir -Force
                Write-Host "  + repaired $d from $found"
            }
        }
    }
}

# Ship Tailscale bootstrap next to the EXE (runs before Chiaki; UAC-friendly)
$ensureTsSrc = Join-Path $PSScriptRoot "ensure-tailscale.ps1"
if (Test-Path $ensureTsSrc) {
    Copy-Item $ensureTsSrc (Join-Path $OutDir "ensure-tailscale.ps1") -Force
}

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
start "" "%~dp0chiaki.exe" --session-server "$SessionServerUrl" %*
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
start "" "%~dp0chiaki.exe" --opengl --session-server "$SessionServerUrl" %*
"@
Set-Content -Path (Join-Path $OutDir "Chiaki-PS5.bat") -Value $launcherNormal -Encoding ASCII
Set-Content -Path (Join-Path $OutDir "Chiaki-PS5-OpenGL.bat") -Value $launcherGl -Encoding ASCII

$readme = @"
Chiaki-ng managed PS5 client
============================
Session server: $SessionServerUrl

Launch (use the .bat, not chiaki.exe alone):
  Chiaki-PS5.bat           (default / Vulkan)
  Chiaki-PS5-OpenGL.bat    (OpenGL)

On first launch the .bat installs/starts Tailscale if needed (UAC may appear),
then Chiaki joins with an auth key from the session server.

Requirements:
  - Network path to $SessionServerUrl

Admin UI: $SessionServerUrl/
Client download page (after stack deploy): http://192.168.1.7:18081/
"@
Set-Content -Path (Join-Path $OutDir "README.txt") -Value $readme -Encoding UTF8

New-Item -ItemType Directory -Force -Path $ClientFiles | Out-Null
if (-not $SkipZip) {
    if (Test-Path $ShareZip) { Remove-Item -Force $ShareZip }
    Compress-Archive -Path (Join-Path $OutDir "*") -DestinationPath $ShareZip -Force
    Write-Host "Wrote $ShareZip"
}

Write-Host ""
Write-Host "Share folder: $OutDir" -ForegroundColor Green
Write-Host "Stack download zip: $ShareZip"
Write-Host "Next: scripts\push-chiaki-stack.bat"

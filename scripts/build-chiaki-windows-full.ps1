<#
.SYNOPSIS
  Install Windows build tools/deps, configure, and build chiaki-ng (VC/Ninja path).

.DESCRIPTION
  Mirrors the official GitHub Actions Windows x64 build as a local bootstrapper:
  - Visual Studio 2022 Build Tools (C++), CMake, Ninja, LLVM (clang-cl)
  - Vulkan SDK, Qt 6 (aqtinstall), FFmpeg, sdl2-compat, shaderc, SPIRV-Cross
  - vcpkg packages, libplacebo
  - cmake configure + build target chiaki

  First run can take a long time and usually needs Administrator for tool installs.
  Re-runs skip already-installed pieces and reuse deps/ + build/.
#>
[CmdletBinding()]
param(
    [string]$QtVersion = "6.8.3",
    [string]$QtArch = "win64_msvc2022_64",
    [string]$VulkanRoot = "",
    [string]$QtRoot = "",
    # Newer than upstream CI pin: VS 17.14 / MSVC 14.44 needs a 2025+ vcpkg toolset detector.
    [string]$VcpkgBaseline = "115f3597926285812b674ca68f46798cbc92faba",
    [string]$LibplaceboTag = "v7.387.0",
    [string]$Sdl2CompatTag = "2.32.74",
    [switch]$SkipToolInstall,
    [switch]$SkipDeps,
    [switch]$CleanBuild
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$DepFolder = Join-Path $RepoRoot "deps"
$BuildDir = Join-Path $RepoRoot "build"
$VcpkgDir = Join-Path $RepoRoot "vcpkg"
$Triplet = "x64-windows"
$env:VCPKG_INSTALLED_DIR = Join-Path $BuildDir "vcpkg_installed"
# Prefer user-writable Vulkan root (C:\VulkanSDK often needs Admin and silent install aborts)
if (-not $VulkanRoot) {
    if (Test-Path "C:\VulkanSDK\Include\vulkan\vulkan.h") {
        $VulkanRoot = "C:\VulkanSDK"
    } else {
        $VulkanRoot = Join-Path $env:LOCALAPPDATA "VulkanSDK"
    }
}
if (-not $QtRoot) {
    if (Test-Path "C:\Qt") { $QtRoot = "C:\Qt" }
    else { $QtRoot = Join-Path $env:LOCALAPPDATA "Qt" }
}
$env:VULKAN_SDK = $VulkanRoot
if (-not $env:VULKAN_SDK.EndsWith("\")) { $env:VULKAN_SDK += "\" }

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==== $Message ====" -ForegroundColor Cyan
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Ensure-Command([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

function Invoke-WingetInstall([string]$Id, [string]$Override = "") {
    if (-not (Ensure-Command "winget")) { throw "winget not found" }
    $args = @("install", "-e", "--id", $Id, "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity")
    if ($Override) { $args += @("--override", $Override) }
    Write-Host "winget $($args -join ' ')"
    & winget @args
    # 0 = ok, -1978335189 = already installed (APPINSTALLER_CLI_ERROR_ALREADY_INSTALLED-ish)
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {
        Write-Warning "winget exit $LASTEXITCODE for $Id (continuing if tool becomes available)"
    }
}

function Invoke-ChocoInstall([string]$Package) {
    if (-not (Ensure-Command "choco")) { return $false }
    Write-Host "choco install $Package -y"
    & choco install $Package -y --no-progress
    return ($LASTEXITCODE -eq 0)
}

function Enter-VsDevShell {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (-not (Test-Path $vswhere)) { throw "Visual Studio Installer / vswhere not found after tool install." }
    $vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vsPath) {
        $vsPath = & $vswhere -latest -products * -property installationPath
    }
    if (-not $vsPath) { throw "No Visual Studio / Build Tools installation found." }
    $vsDevCmd = Join-Path $vsPath "Common7\Tools\VsDevCmd.bat"
    if (-not (Test-Path $vsDevCmd)) { throw "VsDevCmd.bat missing at $vsDevCmd" }
    Write-Host "Loading VS env from $vsPath"
    $tmp = [System.IO.Path]::GetTempFileName()
    cmd /c "`"$vsDevCmd`" -arch=x64 -host_arch=x64 >nul && set" | Out-File -FilePath $tmp -Encoding ascii
    Get-Content $tmp | ForEach-Object {
        if ($_ -match '^(.*?)=(.*)$') {
            [System.Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
        }
    }
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    if (-not (Ensure-Command "cl")) { throw "cl.exe still not on PATH after VsDevCmd" }
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Ensure-Tools {
    Write-Step "Installing / verifying build tools"
    if (-not (Test-IsAdmin) -and -not $SkipToolInstall) {
        Write-Warning "Not running as Administrator. Tool installs via winget/choco may fail."
        Write-Warning "Re-run this .bat as Administrator for first-time setup."
    }

    if (-not $SkipToolInstall) {
        # Visual Studio 2022 Build Tools + C++ workload
        $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
        $hasVc = $false
        if (Test-Path $vswhere) {
            $p = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
            $hasVc = [bool]$p
        }
        if (-not $hasVc) {
            Write-Host "Installing Visual Studio 2022 Build Tools (C++). This can take a long time..."
            $override = "--wait --passive --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended --add Microsoft.VisualStudio.Component.VC.Tools.x86.x64"
            Invoke-WingetInstall "Microsoft.VisualStudio.2022.BuildTools" $override
        } else {
            Write-Host "Visual C++ tools already present: $p"
        }

        if (-not (Ensure-Command "cmake")) {
            Invoke-WingetInstall "Kitware.CMake"
            Refresh-Path
            # Common winget install location if PATH not refreshed in this session
            $cmakeGuess = @(
                "${env:ProgramFiles}\CMake\bin",
                "${env:ProgramFiles(x86)}\CMake\bin"
            )
            foreach ($d in $cmakeGuess) {
                if (Test-Path (Join-Path $d "cmake.exe")) { $env:Path = "$d;$env:Path" }
            }
        }
        if (-not (Ensure-Command "ninja")) {
            Invoke-WingetInstall "Ninja-build.Ninja"
            Refresh-Path
            # Fallback portable ninja if winget unavailable without admin
            if (-not (Ensure-Command "ninja")) {
                $ninjaDir = Join-Path $RepoRoot "tools\ninja"
                $ninjaExe = Join-Path $ninjaDir "ninja.exe"
                if (-not (Test-Path $ninjaExe)) {
                    New-Item -ItemType Directory -Force -Path $ninjaDir | Out-Null
                    $nz = Join-Path $ninjaDir "ninja.zip"
                    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/ninja-build/ninja/releases/download/v1.12.1/ninja-win.zip" -OutFile $nz
                    Expand-Archive -Force -LiteralPath $nz -DestinationPath $ninjaDir
                    Remove-Item $nz -Force -ErrorAction SilentlyContinue
                }
                $env:Path = "$ninjaDir;$env:Path"
            }
        }
        if (-not (Ensure-Command "clang-cl")) {
            Invoke-WingetInstall "LLVM.LLVM"
            Refresh-Path
            $llvmBin = Join-Path ${env:ProgramFiles} "LLVM\bin"
            if (Test-Path (Join-Path $llvmBin "clang-cl.exe")) { $env:Path = "$llvmBin;$env:Path" }
        }
        Refresh-Path
    }

    Enter-VsDevShell
    # VsDevCmd replaces PATH — re-attach tools we installed
    foreach ($d in @(
        "${env:ProgramFiles}\CMake\bin",
        "${env:ProgramFiles}\LLVM\bin",
        (Join-Path $RepoRoot "tools\ninja"),
        "${env:ProgramFiles}\Git\cmd"
    )) {
        if (Test-Path $d) { $env:Path = "$d;$env:Path" }
    }
    # Ensure portable ninja exists
    if (-not (Ensure-Command "ninja")) {
        $ninjaDir = Join-Path $RepoRoot "tools\ninja"
        $ninjaExe = Join-Path $ninjaDir "ninja.exe"
        if (-not (Test-Path $ninjaExe)) {
            New-Item -ItemType Directory -Force -Path $ninjaDir | Out-Null
            $nz = Join-Path $ninjaDir "ninja.zip"
            Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/ninja-build/ninja/releases/download/v1.12.1/ninja-win.zip" -OutFile $nz
            Expand-Archive -Force -LiteralPath $nz -DestinationPath $ninjaDir
            Remove-Item $nz -Force -ErrorAction SilentlyContinue
        }
        $env:Path = "$ninjaDir;$env:Path"
    }

    foreach ($tool in @("cmake", "ninja", "git", "python")) {
        if (-not (Ensure-Command $tool)) { throw "Required tool missing: $tool" }
        Write-Host ("{0}: {1}" -f $tool, (Get-Command $tool).Source)
    }
    if (-not (Ensure-Command "clang-cl")) {
        Write-Warning "clang-cl not found; meson/libplacebo expects clang-cl. Install LLVM and re-run."
        throw "clang-cl required (install LLVM.LLVM)"
    }
    $env:CC = "clang-cl.exe"
    $env:CXX = "clang-cl.exe"
}

function Ensure-PythonPackages {
    Write-Step "Python packages (meson, aqtinstall, protobuf)"
    & python -m pip install --upgrade pip setuptools wheel
    & python -m pip install --upgrade meson ninja aqtinstall "protobuf>=4" grpcio-tools scons
}

function Ensure-ProtocOnPath {
    $candidates = @(
        (Join-Path $env:VCPKG_INSTALLED_DIR "$Triplet\tools\protobuf"),
        (Join-Path $env:VCPKG_INSTALLED_DIR "$Triplet\bin"),
        (Join-Path $BuildDir "vcpkg_installed\$Triplet\tools\protobuf"),
        (Join-Path $BuildDir "vcpkg_installed\$Triplet\bin")
    )
    foreach ($d in $candidates) {
        $exe = Join-Path $d "protoc.exe"
        if (Test-Path $exe) {
            $env:Path = "$d;$env:Path"
            Write-Host "protoc: $exe"
            return
        }
    }
    if (-not (Ensure-Command "protoc")) {
        Write-Warning "protoc.exe not found yet (needed for nanopb). Will retry after vcpkg."
    }
}

function Invoke-Git {
    # git writes progress to stderr; with $ErrorActionPreference=Stop that becomes a terminating error.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & git @args 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                Write-Host $_.ToString()
            } else {
                Write-Host $_
            }
        }
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Get-GitmodulesMap {
    $map = @{}
    $path = $null
    $url = $null
    Get-Content (Join-Path $RepoRoot ".gitmodules") | ForEach-Object {
        if ($_ -match '^\s*path\s*=\s*(.+)$') { $path = $matches[1].Trim() }
        elseif ($_ -match '^\s*url\s*=\s*(.+)$') {
            $url = $matches[1].Trim()
            if ($path -and $url) { $map[$path] = $url }
            $path = $null; $url = $null
        }
    }
    return $map
}

function Ensure-SubmoduleCheckout([string]$RelPath, [string]$Url, [string]$Commit = "") {
    $dest = Join-Path $RepoRoot $RelPath
    $markerFiles = @(
        (Join-Path $dest "CMakeLists.txt"),
        (Join-Path $dest "include\curl\curl.h"),
        (Join-Path $dest "src\gf_cpu.c"),
        (Join-Path $dest "README.md"),
        (Join-Path $dest "readme.md")
    )
    $populated = $false
    foreach ($m in $markerFiles) {
        if (Test-Path $m) { $populated = $true; break }
    }
    if ($populated -and $Commit -and (Test-Path (Join-Path $dest ".git"))) {
        Push-Location $dest
        try {
            $head = cmd /c "git rev-parse HEAD 2>nul"
            if ($head -and ($head.Trim().StartsWith($Commit.Substring(0, [Math]::Min(7, $Commit.Length))))) { return }
        } finally { Pop-Location }
    } elseif ($populated -and -not $Commit) {
        return
    }

    Write-Host "Checking out submodule $RelPath ($Commit)"
    if (Test-Path $dest) {
        # Empty placeholder dirs from zip/source exports block git clone
        $hasGit = Test-Path (Join-Path $dest ".git")
        if (-not $hasGit) {
            Remove-Item -Recurse -Force $dest -ErrorAction SilentlyContinue
        }
    }
    $parent = Split-Path -Parent $dest
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    if (-not (Test-Path (Join-Path $dest ".git"))) {
        $rc = Invoke-Git clone --recurse-submodules $Url $dest
        if ($rc -ne 0) { throw "git clone failed for $RelPath from $Url" }
    }
    if ($Commit) {
        Push-Location $dest
        try {
            Invoke-Git fetch --depth 1 origin $Commit | Out-Null
            $rc = Invoke-Git checkout $Commit
            if ($rc -ne 0) {
                Invoke-Git fetch origin $Commit | Out-Null
                $rc = Invoke-Git checkout $Commit
            }
            if ($rc -ne 0) {
                Invoke-Git fetch --unshallow | Out-Null
                $rc = Invoke-Git checkout $Commit
            }
            if ($rc -ne 0) { throw "git checkout $Commit failed for $RelPath" }
            Invoke-Git submodule update --init --recursive | Out-Null
        } finally { Pop-Location }
    }
}

function Ensure-Submodules {
    Write-Step "Git submodules"
    Invoke-Git submodule update --init --recursive | Out-Null

    # This tree may be a source export without gitlinks — clone missing deps from .gitmodules.
    # Pins match streetpea/chiaki-ng upstream submodule SHAs (main at time of script authoring).
    $pins = @{
        "third-party/nanopb"          = "160d4f09e5fabb2b66aa2dea32d4f38ace2c4b3f"
        "third-party/curl"            = "75a2079d5c28debb2eaa848ca9430f1fe0d7844c"
        "third-party/gf-complete"     = "fa54a4670a5705c84abf6c24b92b0cd479625478"
        "third-party/jerasure"        = "505ccb4bc69eee8d7ea40a6089a056b99671134f"
        "third-party/cpp-steam-tools" = "94a31a3fe901b90805d81757028cb55af6c4ff44"
        "test/munit"                  = "cfc3717cc0cff59ea1e88d5ea13e93621157f3cb"
    }
    $urls = Get-GitmodulesMap
    foreach ($rel in $pins.Keys) {
        if (-not $urls.ContainsKey($rel)) { throw ".gitmodules missing path $rel" }
        Ensure-SubmoduleCheckout $rel $urls[$rel] $pins[$rel]
    }

    foreach ($check in @(
        "third-party\nanopb\CMakeLists.txt",
        "third-party\curl\include\curl\curl.h",
        "third-party\gf-complete\src\gf_cpu.c",
        "third-party\cpp-steam-tools\CMakeLists.txt"
    )) {
        if (-not (Test-Path (Join-Path $RepoRoot $check))) {
            throw "Required submodule file missing after checkout: $check"
        }
    }
    Write-Host "Submodules ready"
}

function Resolve-VulkanRoot([string]$Root) {
    foreach ($incName in @("Include\vulkan\vulkan.h", "include\vulkan\vulkan.h")) {
        if (Test-Path (Join-Path $Root $incName)) { return $Root }
    }
    $alt = Get-ChildItem $Root -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if ($alt) {
        foreach ($incName in @("Include\vulkan\vulkan.h", "include\vulkan\vulkan.h")) {
            if (Test-Path (Join-Path $alt.FullName $incName)) { return $alt.FullName }
        }
    }
    return $null
}

function Set-VulkanEnv([string]$Root) {
    $script:VulkanRoot = $Root
    $env:VULKAN_SDK = $Root.TrimEnd('\') + "\"
    Write-Host "VULKAN_SDK=$($env:VULKAN_SDK)"
}

function Ensure-Vulkan {
    Write-Step "Vulkan SDK"
    foreach ($candidate in @($VulkanRoot, "C:\VulkanSDK", (Join-Path $env:LOCALAPPDATA "VulkanSDK"))) {
        if (-not $candidate) { continue }
        $resolved = Resolve-VulkanRoot $candidate
        if ($resolved) {
            Set-VulkanEnv $resolved
            Write-Host "Vulkan SDK present at $resolved"
            return
        }
    }

    # LunarG silent installer REQUIRES Administrator elevation.
    if (Test-IsAdmin) {
        New-Item -ItemType Directory -Force -Path $VulkanRoot | Out-Null
        $ver = $null
        try {
            $jsonText = (Invoke-WebRequest -UseBasicParsing -Uri "https://vulkan.lunarg.com/sdk/latest.json").Content
            $ver = ($jsonText | ConvertFrom-Json).windows
        } catch {
            Write-Warning "Could not query latest Vulkan version: $_"
        }
        if (-not $ver) { $ver = "1.4.321.1" }
        Write-Host "Downloading Vulkan SDK $ver"
        $installer = Join-Path $RepoRoot "VulkanSDK.exe"
        if (-not (Test-Path $installer) -or ((Get-Item $installer).Length -lt 1MB)) {
            $url = "https://sdk.lunarg.com/sdk/download/$ver/windows/vulkansdk-windows-X64-$ver.exe"
            & curl.exe -L --fail --retry 3 -o $installer $url
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path $installer)) {
                throw "Failed to download Vulkan SDK from $url"
            }
        }
        Write-Host "Installing Vulkan SDK silently to $VulkanRoot"
        & $installer --root $VulkanRoot --accept-licenses --default-answer --confirm-command install
        $resolved = Resolve-VulkanRoot $VulkanRoot
        if ($resolved) {
            Set-VulkanEnv $resolved
            Write-Host "Vulkan SDK ready: $resolved"
            return
        }
        Write-Warning "LunarG Vulkan install failed; will use vcpkg vulkan after vcpkg install."
    } else {
        Write-Warning "Not Administrator — LunarG Vulkan installer cannot elevate. Will use vcpkg vulkan headers/loader instead."
        Write-Warning "For a full LunarG SDK, right-click scripts\build-chiaki-share.bat → Run as administrator."
    }
    $script:VulkanFromVcpkg = $true
}

function Ensure-VulkanFromVcpkg {
    if (-not $script:VulkanFromVcpkg) { return }
    Write-Step "Vulkan via vcpkg (no-admin fallback)"
    $vcpkgInst = Join-Path $env:VCPKG_INSTALLED_DIR $Triplet
    $resolved = Resolve-VulkanRoot $vcpkgInst
    if (-not $resolved) {
        throw "vcpkg vulkan headers not found under $vcpkgInst. Ensure vcpkg.json includes vulkan and install succeeded."
    }
    # Create a VULKAN_SDK-style shim (capital Include/Lib) for FindVulkan / meson
    $shim = Join-Path $DepFolder "VulkanSDK-shim"
    New-Item -ItemType Directory -Force -Path $shim | Out-Null
    foreach ($pair in @(
        @{ Src = "include"; Dst = "Include" },
        @{ Src = "lib"; Dst = "Lib" },
        @{ Src = "bin"; Dst = "Bin" }
    )) {
        $src = Join-Path $vcpkgInst $pair.Src
        $dst = Join-Path $shim $pair.Dst
        if (Test-Path $src) {
            if (Test-Path $dst) { Remove-Item $dst -Force -Recurse -ErrorAction SilentlyContinue }
            cmd /c "mklink /J `"$dst`" `"$src`"" | Out-Null
            if (-not (Test-Path $dst)) {
                New-Item -ItemType Directory -Force -Path $dst | Out-Null
                Copy-Item (Join-Path $src "*") $dst -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    Set-VulkanEnv $shim
}

function Ensure-Qt {
    if ($QtVersion -notmatch '^\d+\.\d+') {
        throw "Invalid QtVersion '$QtVersion' (was a switch like -SkipDeps mis-bound?). Pass -SkipDeps as a switch, not a positional string."
    }
    Write-Step "Qt $QtVersion ($QtArch)"
    # aqt layout: C:\Qt\6.8.3\msvc2022_64
    $guess = Join-Path $QtRoot "$QtVersion\msvc2022_64"
    if ($QtArch -match "msvc2019") { $guess = Join-Path $QtRoot "$QtVersion\msvc2019_64" }
    if (Test-Path (Join-Path $guess "bin\qmake.exe")) {
        $script:QtPrefixPath = $guess
        Write-Host "Qt already at $script:QtPrefixPath"
        $env:PATH = "$(Join-Path $script:QtPrefixPath 'bin');$env:PATH"
        return
    }
    Write-Host "Installing Qt via aqtinstall (first time is large)..."
    & python -m aqt install-qt windows desktop $QtVersion $QtArch -O $QtRoot `
        -m qtwebengine qtpositioning qtwebchannel qtwebsockets qtserialport
    if ($LASTEXITCODE -ne 0) { throw "aqtinstall Qt failed" }
    if (-not (Test-Path (Join-Path $guess "bin\qmake.exe"))) {
        throw "Qt install missing qmake at $guess"
    }
    $script:QtPrefixPath = $guess
    $env:PATH = "$(Join-Path $script:QtPrefixPath 'bin');$env:PATH"
    Write-Host "Qt ready: $script:QtPrefixPath"
}

function Ensure-FfmpegAndSdl {
    Write-Step "FFmpeg + sdl2-compat into deps/"
    New-Item -ItemType Directory -Force -Path $DepFolder | Out-Null
    $ffmpegMarker = Join-Path $DepFolder "bin\avcodec-61.dll"
    # versioned dll names vary; check avcodec*.dll
    $hasFfmpeg = (Get-ChildItem (Join-Path $DepFolder "bin") -Filter "avcodec-*.dll" -ErrorAction SilentlyContinue | Measure-Object).Count -gt 0
    if (-not $hasFfmpeg) {
        $zip = Join-Path $RepoRoot "ffmpeg-win64.zip"
        $url = "https://github.com/streetpea/FFmpeg-Builds/releases/download/latest/ffmpeg-n9.0-latest-win64-gpl-shared-9.0.zip"
        Write-Host "Downloading FFmpeg..."
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip
        $extract = Join-Path $RepoRoot "ffmpeg-extract"
        if (Test-Path $extract) { Remove-Item -Recurse -Force $extract }
        Expand-Archive -LiteralPath $zip -DestinationPath $extract
        $inner = Get-ChildItem $extract -Directory | Select-Object -First 1
        # Merge into deps
        Copy-Item -Path (Join-Path $inner.FullName "*") -Destination $DepFolder -Recurse -Force
        Remove-Item -Recurse -Force $extract -ErrorAction SilentlyContinue
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
    } else {
        Write-Host "FFmpeg DLLs already in deps/bin"
    }

    $sdlZip = Join-Path $RepoRoot "sdl2-compat.zip"
    $sdlUrl = "https://github.com/libsdl-org/sdl2-compat/releases/download/release-$Sdl2CompatTag/sdl2-compat-$Sdl2CompatTag-win32-x64.zip"
    Write-Host "Downloading sdl2-compat $Sdl2CompatTag"
    Invoke-WebRequest -UseBasicParsing -Uri $sdlUrl -OutFile $sdlZip
    $sdlDir = Join-Path $RepoRoot "sdl2-compat-extract"
    if (Test-Path $sdlDir) { Remove-Item -Recurse -Force $sdlDir }
    Expand-Archive -Force -LiteralPath $sdlZip -DestinationPath $sdlDir
    New-Item -ItemType Directory -Force -Path (Join-Path $DepFolder "bin") | Out-Null
    Get-ChildItem $sdlDir -Filter "*.dll" -Recurse | Copy-Item -Force -Destination (Join-Path $DepFolder "bin")
    Remove-Item -Recurse -Force $sdlDir -ErrorAction SilentlyContinue
    Remove-Item $sdlZip -Force -ErrorAction SilentlyContinue
}

function Resolve-ShadercArtifactUrl {
    # Badges often go stale; prefer listing the GCS bucket for the newest release zip.
    $prefixes = @(
        "artifacts/prod/graphics_shader_compiler/shaderc/windows/vs2022_amd64_release_continuous/",
        "artifacts/prod/graphics_shader_compiler/shaderc/windows/vs2019_release_continuous/"
    )
    foreach ($prefix in $prefixes) {
        try {
            $listUrl = "https://storage.googleapis.com/shaderc?prefix=$prefix&max-keys=1000"
            Write-Host "Listing shaderc artifacts: $prefix"
            $xmlText = (Invoke-WebRequest -UseBasicParsing -Uri $listUrl -TimeoutSec 60).Content
            [xml]$doc = $xmlText
            $keys = @($doc.ListBucketResult.Contents | ForEach-Object { $_.Key } | Where-Object { $_ -match 'install\.zip$' })
            if ($keys.Count -gt 0) {
                $latest = $keys | Sort-Object | Select-Object -Last 1
                return "https://storage.googleapis.com/shaderc/$latest"
            }
        } catch {
            Write-Warning "GCS list failed for $prefix : $($_.Exception.Message)"
        }
    }
    # Last resort: badge meta-refresh (may 404)
    foreach ($badge in @(
        "https://storage.googleapis.com/shaderc/badges/build_link_windows_vs2022_amd64_release.html",
        "https://storage.googleapis.com/shaderc/badges/build_link_windows_vs2019_release.html"
    )) {
        try {
            $html = (Invoke-WebRequest -UseBasicParsing -Uri $badge -TimeoutSec 30).Content
            $m = [regex]::Match($html, 'url=([^"]+)')
            if ($m.Success) { return $m.Groups[1].Value }
        } catch {
            Write-Warning "Badge failed: $badge"
        }
    }
    return $null
}

function Ensure-Shaderc {
    Write-Step "shaderc prebuilt"
    if (Test-Path (Join-Path $DepFolder "bin\shaderc_shared.dll")) {
        Write-Host "shaderc already present"
        return
    }
    $url = Resolve-ShadercArtifactUrl
    if (-not $url) { throw "Could not resolve shaderc download URL" }
    Write-Host "Downloading shaderc: $url"
    $ext = [IO.Path]::GetExtension(($url -split '\?')[0])
    if (-not $ext) { $ext = ".zip" }
    $archive = Join-Path $RepoRoot ("shaderc-install" + $ext)
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive -TimeoutSec 600
    if (-not (Test-Path $archive) -or ((Get-Item $archive).Length -lt 1MB)) {
        throw "shaderc download failed or too small: $archive"
    }
    $extractRoot = Join-Path $RepoRoot "shaderc-extract"
    if (Test-Path $extractRoot) { Remove-Item -Recurse -Force $extractRoot }
    New-Item -ItemType Directory -Force -Path $extractRoot | Out-Null
    if ($archive -match '\.(tgz|tar\.gz)$') {
        & tar.exe -xzf $archive -C $extractRoot
        if ($LASTEXITCODE -ne 0) { throw "tar extract shaderc failed" }
    } else {
        Expand-Archive -LiteralPath $archive -DestinationPath $extractRoot -Force
    }
    $candidates = @(
        (Join-Path $extractRoot "install"),
        (Join-Path $RepoRoot "install"),
        $extractRoot
    ) + @(Get-ChildItem $extractRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $copied = $false
    foreach ($src in $candidates) {
        if (-not (Test-Path $src)) { continue }
        if (Test-Path (Join-Path $src "bin\shaderc_shared.dll")) {
            Copy-Item -Path (Join-Path $src "*") -Destination $DepFolder -Recurse -Force
            $copied = $true
            break
        }
        $dll = Get-ChildItem $src -Recurse -Filter "shaderc_shared.dll" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($dll) {
            $root = Split-Path -Parent (Split-Path -Parent $dll.FullName)
            Copy-Item -Path (Join-Path $root "*") -Destination $DepFolder -Recurse -Force
            $copied = $true
            break
        }
    }
    Remove-Item -Recurse -Force $extractRoot -ErrorAction SilentlyContinue
    Remove-Item $archive -Force -ErrorAction SilentlyContinue
    if (Test-Path (Join-Path $RepoRoot "install")) {
        Remove-Item -Recurse -Force (Join-Path $RepoRoot "install") -ErrorAction SilentlyContinue
    }
    if (-not $copied -or -not (Test-Path (Join-Path $DepFolder "bin\shaderc_shared.dll"))) {
        throw "shaderc_shared.dll missing after extract"
    }
    Write-Host "shaderc ready in deps/bin"
}

function Ensure-SpirvCross {
    Write-Step "SPIRV-Cross"
    if (Test-Path (Join-Path $DepFolder "bin\spirv-cross-c-shared.dll")) {
        Write-Host "SPIRV-Cross already present"
        return
    }
    $src = Join-Path $RepoRoot "SPIRV-Cross"
    if (-not (Test-Path $src)) {
        & git clone https://github.com/KhronosGroup/SPIRV-Cross.git $src
    }
    $b = Join-Path $src "build"
    & cmake -S $src -B $b -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$DepFolder" -DSPIRV_CROSS_SHARED=ON
    & cmake --build $b --config Release
    & cmake --install $b
}

function Ensure-Vcpkg {
    Write-Step "vcpkg ($VcpkgBaseline)"
    # VS Build Tools injects VCPKG_ROOT pointing at its bundled tree — that breaks our clone.
    if ($env:VCPKG_ROOT -and ($env:VCPKG_ROOT -ne $VcpkgDir)) {
        Write-Host "Clearing conflicting VCPKG_ROOT=$($env:VCPKG_ROOT)"
        Remove-Item Env:VCPKG_ROOT -ErrorAction SilentlyContinue
    }
    $env:VCPKG_ROOT = $VcpkgDir
    $vsPath = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($vsPath) {
        $env:VCPKG_VISUAL_STUDIO_PATH = $vsPath
        Write-Host "VCPKG_VISUAL_STUDIO_PATH=$vsPath"
    }

    if (-not (Test-Path $VcpkgDir)) {
        & git clone https://github.com/microsoft/vcpkg.git $VcpkgDir
    }
    Push-Location $VcpkgDir
    try {
        & git fetch --depth 1 origin $VcpkgBaseline
        & git checkout $VcpkgBaseline
        # Always re-bootstrap after baseline change so tool matches scripts/
        & .\bootstrap-vcpkg.bat -disableMetrics
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path ".\vcpkg.exe")) { throw "bootstrap-vcpkg failed" }
        New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
        & .\vcpkg.exe install --triplet $Triplet `
            --vcpkg-root="$VcpkgDir" `
            --x-install-root="$env:VCPKG_INSTALLED_DIR" `
            --x-manifest-root="$RepoRoot"
        if ($LASTEXITCODE -ne 0) { throw "vcpkg install failed" }
    } finally {
        Pop-Location
    }
}

function Ensure-Libplacebo {
    Write-Step "libplacebo $LibplaceboTag"
    $src = Join-Path $RepoRoot "libplacebo"
    if (-not (Test-Path $src)) {
        & git clone --recursive https://github.com/haasn/libplacebo.git $src
    }
    Push-Location $src
    try {
        & git fetch --tags
        & git checkout --recurse-submodules $LibplaceboTag
        $vcpkgInst = Join-Path $env:VCPKG_INSTALLED_DIR $Triplet
        $mesonBuild = Join-Path $src "build"
        if ($CleanBuild -and (Test-Path $mesonBuild)) { Remove-Item -Recurse -Force $mesonBuild }
        $native = Join-Path $RepoRoot "meson.ini"
        & meson setup `
            --prefix $DepFolder `
            --native-file $native `
            "--pkg-config-path=['$vcpkgInst\lib\pkgconfig','$vcpkgInst\share\pkgconfig','$DepFolder\lib\pkgconfig']" `
            "--cmake-prefix-path=['$vcpkgInst', '$($env:VULKAN_SDK.TrimEnd('\'))', '$DepFolder']" `
            "-Dc_args=/I $($env:VULKAN_SDK)Include" `
            "-Dcpp_args=/I $($env:VULKAN_SDK)Include" `
            "-Dc_link_args=/LIBPATH:$($env:VULKAN_SDK)Lib" `
            "-Dcpp_link_args=/LIBPATH:$($env:VULKAN_SDK)Lib" `
            -Ddemos=false `
            $mesonBuild
        & ninja -C $mesonBuild
        & ninja -C $mesonBuild install
    } finally {
        Pop-Location
    }
}

function Build-Chiaki {
    Write-Step "Configure + build chiaki"
    Ensure-ProtocOnPath
    $patch = Join-Path $RepoRoot "scripts\windows-vc\gf-complete.patch"
    if (Test-Path $patch) {
        Push-Location $RepoRoot
        try {
            & git apply --ignore-whitespace --verbose --directory=third-party/gf-complete/ $patch
        } catch {
            Write-Warning "gf-complete patch apply skipped/failed (may already be applied): $_"
        } finally {
            Pop-Location
        }
    }

    if ($CleanBuild -and (Test-Path $BuildDir)) {
        # Keep vcpkg_installed
        Get-ChildItem $BuildDir -Force | Where-Object { $_.Name -ne "vcpkg_installed" } | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

    $python = (Get-Command python).Source
    $toolchain = Join-Path $VcpkgDir "scripts\buildsystems\vcpkg.cmake"
    $prefix = "$DepFolder;$($env:VULKAN_SDK.TrimEnd('\'));$script:QtPrefixPath"

    & cmake -S $RepoRoot -B $BuildDir -G Ninja `
        "-DCMAKE_TOOLCHAIN_FILE=$toolchain" `
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=TRUE" `
        "-DCMAKE_BUILD_TYPE=Release" `
        "-DCHIAKI_ENABLE_CLI=OFF" `
        "-DCHIAKI_GUI_ENABLE_SDL_GAMECONTROLLER=ON" `
        "-DCHIAKI_ENABLE_STEAMDECK_NATIVE=OFF" `
        "-DPYTHON_EXECUTABLE=$python" `
        "-DCMAKE_PREFIX_PATH=$prefix"
    if ($LASTEXITCODE -ne 0) { throw "cmake configure failed" }

    & cmake --build $BuildDir --config Release --target chiaki
    if ($LASTEXITCODE -ne 0) { throw "cmake build chiaki failed" }

    $exe = Join-Path $BuildDir "gui\CloudPS.exe"
    if (-not (Test-Path $exe)) { $exe = Join-Path $BuildDir "gui\chiaki.exe" }
    if (-not (Test-Path $exe)) { throw "Build finished but $exe missing" }
    Write-Host "Built: $exe" -ForegroundColor Green
}

# ---- main ----
Write-Host "Chiaki-ng full Windows build"
Write-Host "Repo: $RepoRoot"

Ensure-Tools
Ensure-PythonPackages
Ensure-Submodules
if (-not $SkipDeps) {
    Ensure-Vulkan
    Ensure-Qt
    Ensure-FfmpegAndSdl
    Ensure-Shaderc
    Ensure-SpirvCross
    Ensure-Vcpkg
    Ensure-ProtocOnPath
    Ensure-VulkanFromVcpkg
    Ensure-Libplacebo
} else {
    Ensure-ProtocOnPath

    # Still need Qt + Vulkan on PATH/prefix for cmake when skipping dep installs
    $guess = Join-Path $QtRoot "$QtVersion\msvc2022_64"
    if (Test-Path (Join-Path $guess "bin\qmake.exe")) {
        $script:QtPrefixPath = $guess
        $env:PATH = "$(Join-Path $script:QtPrefixPath 'bin');$env:PATH"
    }
    $shim = Join-Path $DepFolder "VulkanSDK-shim"
    foreach ($candidate in @($shim, $VulkanRoot, "C:\VulkanSDK", (Join-Path $env:LOCALAPPDATA "VulkanSDK"), (Join-Path $env:VCPKG_INSTALLED_DIR $Triplet))) {
        $resolved = Resolve-VulkanRoot $candidate
        if ($resolved) { Set-VulkanEnv $resolved; break }
    }
}
Build-Chiaki
Write-Host ""
Write-Host "Full build complete." -ForegroundColor Green

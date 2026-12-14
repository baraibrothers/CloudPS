<#
.SYNOPSIS
  Install tools/deps (if needed), build chiaki-ng, and package a shareable Windows portable app.

.DESCRIPTION
  Asks Testing vs Release (unless -Testing / -Release is passed):

  Testing (Y):
    Build + package locally only. No Chromebox upload, no release JSON.

  Release (N):
    FIRST asks for the Chromebox SSH password and proves login (LAN / Tailscale hop).
    Aborts with no version bump and no build if SSH auth fails. Then bumps version
    from live ps5cloud.json, package, write update-manifest, upload zip(+versioned)+manifest
    to Chromebox client-files, then push ps5cloud.json via .github/token.txt.

  Use -PackageOnly to skip the full bootstrap/build and only package an existing exe.
#>
[CmdletBinding()]
param(
    [string]$SessionServerUrl = "https://cloudps5.knightflix.in",
    [string]$ConfigUrl = "https://raw.githubusercontent.com/baraibrothers/Button-config/main/ps5cloud.json",
    [string]$AppVersion = "",
    [string]$BuildDir = "",
    [string]$OutDir = "",
    [switch]$PackageOnly,
    [switch]$SkipToolInstall,
    [switch]$SkipDeps,
    [switch]$CleanBuild,
    [switch]$SkipZip,
    [switch]$StaticSessionUrl,
    [switch]$Testing,
    [switch]$Release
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

# ---- Testing vs Release mode ----
if ($Testing -and $Release) {
    throw "Pass only one of -Testing or -Release"
}
if (-not $Testing -and -not $Release) {
    if ($env:CLOUDPS_TESTING -eq "1") {
        $Testing = $true
    } elseif ($env:CLOUDPS_RELEASE -eq "1") {
        $Release = $true
    } elseif ([Environment]::UserInteractive) {
        Write-Host ""
        Write-Host "Are you doing testing?" -ForegroundColor Cyan
        Write-Host "  Y = Testing  — build locally only (no Chromebox upload, no release JSON)"
        Write-Host "  N = Release  — asks Chromebox SSH password + proves login first, then version bump + upload + GitHub JSON"
        $ans = Read-Host "Testing (Y/N)"
        if ($ans -match '^[Yy]') { $Testing = $true } else { $Release = $true }
    } else {
        # Non-interactive default: testing (safer — never push by accident)
        $Testing = $true
        Write-Host "Non-interactive: defaulting to -Testing" -ForegroundColor Yellow
    }
}
$IsRelease = [bool]$Release
$IsTesting = -not $IsRelease

Write-Host "Repo: $RepoRoot"
Write-Host "BuildDir: $BuildDir"
Write-Host "OutDir: $OutDir"
Write-Host "Log: $ChiakiShareLog"
Write-Host ("Mode: " + $(if ($IsRelease) { "RELEASE" } else { "TESTING (local only)" })) -ForegroundColor $(if ($IsRelease) { "Magenta" } else { "Yellow" })
if ($StaticSessionUrl) {
    Write-Host "Session server (static): $SessionServerUrl"
} else {
    Write-Host "Session server: dynamic from $ConfigUrl (fallback $SessionServerUrl)"
}

function Test-TcpOpen([string]$TargetHost, [int]$Port = 22, [int]$TimeoutMs = 2500) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect($TargetHost, $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if ($ok) {
            try { $client.EndConnect($iar) } catch { $ok = $false }
        }
        if ($client.Connected) { $client.Close() } else { try { $client.Close() } catch {} }
        return [bool]$ok
    } catch {
        return $false
    }
}

function Get-ChromeboxHostCandidates([string]$Preferred) {
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($h in @(
        $Preferred,
        $env:CHROMEBOX_HOST,
        "192.168.1.7",
        "100.103.71.87"
    )) {
        if ([string]::IsNullOrWhiteSpace($h)) { continue }
        $h = $h.Trim()
        if (-not $list.Contains($h)) { $list.Add($h) }
    }
    return $list
}

function Request-ChromeboxSshPassword {
    <# Ask once up front; reused for preflight login + later Chromebox upload. #>
    if ($env:CHROMEBOX_SSH_PASS) {
        Write-Host "Using CHROMEBOX_SSH_PASS from environment (not echoed)." -ForegroundColor DarkGray
        return
    }
    if (-not [Environment]::UserInteractive) {
        throw "RELEASE ABORTED: set CHROMEBOX_SSH_PASS for non-interactive release. No version bump, no build."
    }
    $hostHint = if ($env:CHROMEBOX_HOST) { $env:CHROMEBOX_HOST } else { "192.168.1.7" }
    Write-Host ""
    Write-Host "Chromebox SSH password is required BEFORE any version bump or build." -ForegroundColor Cyan
    Write-Host "Enter password for root@${hostHint} (not stored in git):" -ForegroundColor Cyan
    $secure = Read-Host -AsSecureString "Password"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $env:CHROMEBOX_SSH_PASS = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    if (-not $env:CHROMEBOX_SSH_PASS) {
        throw "RELEASE ABORTED: Chromebox password required. No version bump, no build."
    }
}

function Test-ChromeboxSshLogin {
    param(
        [Parameter(Mandatory = $true)][string]$TargetHost,
        [int]$TimeoutSec = 20
    )
    if (-not $env:CHROMEBOX_SSH_PASS) { return $false }
    $pyFile = Join-Path $env:TEMP ("cloudps-ssh-preflight-{0}.py" -f [guid]::NewGuid().ToString("n"))
    $pyBody = @'
import os, sys
try:
    import paramiko
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--user", "paramiko"])
    import paramiko
host = os.environ["CHROMEBOX_SSH_HOST"]
password = os.environ["CHROMEBOX_SSH_PASS"]
timeout = int(os.environ.get("CHROMEBOX_SSH_TIMEOUT", "20"))
client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    client.connect(host, username="root", password=password, timeout=timeout, allow_agent=False, look_for_keys=False)
    stdin, stdout, stderr = client.exec_command("echo cloudps-ssh-ok", timeout=timeout)
    out = (stdout.read() or b"").decode("utf-8", "replace").strip()
    code = stdout.channel.recv_exit_status()
    client.close()
    if code != 0 or "cloudps-ssh-ok" not in out:
        raise SystemExit(2)
except Exception as e:
    print(f"ssh_login_failed: {e}", file=sys.stderr)
    raise SystemExit(1)
print(f"ssh_login_ok:{host}", flush=True)
'@
    $prevHost = $env:CHROMEBOX_SSH_HOST
    $prevTimeout = $env:CHROMEBOX_SSH_TIMEOUT
    try {
        Set-Content -Path $pyFile -Value $pyBody -Encoding UTF8
        $env:CHROMEBOX_SSH_HOST = $TargetHost
        $env:CHROMEBOX_SSH_TIMEOUT = [string]$TimeoutSec
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $output = & python $pyFile 2>&1
        $code = $LASTEXITCODE
        $ErrorActionPreference = $prevEap
        if ($code -eq 0) {
            Write-Host "Chromebox SSH login OK: root@${TargetHost}" -ForegroundColor Green
            return $true
        }
        $msg = ($output | Out-String).Trim()
        if ($msg) { Write-Host "  SSH login failed on ${TargetHost}: $msg" -ForegroundColor DarkYellow }
        else { Write-Host "  SSH login failed on ${TargetHost}" -ForegroundColor DarkYellow }
        return $false
    } finally {
        Remove-Item -Force $pyFile -ErrorAction SilentlyContinue
        if ($null -eq $prevHost) { Remove-Item Env:CHROMEBOX_SSH_HOST -ErrorAction SilentlyContinue }
        else { $env:CHROMEBOX_SSH_HOST = $prevHost }
        if ($null -eq $prevTimeout) { Remove-Item Env:CHROMEBOX_SSH_TIMEOUT -ErrorAction SilentlyContinue }
        else { $env:CHROMEBOX_SSH_TIMEOUT = $prevTimeout }
    }
}

function Ensure-ChromeboxReachableForRelease {
    <#
      Release preflight: ask SSH password + prove login BEFORE any version bump or build.
      Tries LAN/Tailscale IPs, then optional session-grant Tailscale hop (same as push-chiaki-stack).
    #>
    $preferred = if ($env:CHROMEBOX_HOST) { $env:CHROMEBOX_HOST } else { "192.168.1.7" }
    Write-Host ""
    Write-Host "Release preflight: Chromebox SSH password + login before version bump / build..." -ForegroundColor Cyan
    Request-ChromeboxSshPassword

    foreach ($h in (Get-ChromeboxHostCandidates $preferred)) {
        if (-not (Test-TcpOpen $h 22 2500)) {
            Write-Host "  SSH port closed: ${h}:22"
            continue
        }
        Write-Host "  Port 22 open on ${h} — trying password login..."
        if (Test-ChromeboxSshLogin -TargetHost $h) {
            $env:CHROMEBOX_HOST = $h
            return $h
        }
    }

    $ts = Join-Path ${env:ProgramFiles} "Tailscale\tailscale.exe"
    if (-not (Test-Path $ts)) {
        throw "RELEASE ABORTED: Chromebox SSH login failed ($((Get-ChromeboxHostCandidates $preferred) -join ', ')). Check password / Tailscale (haos 192.168.1.0/24) or set CHROMEBOX_HOST. No version bump, no build."
    }

    Write-Host "Trying Tailscale hop so Chromebox 192.168.1.7 is routable via haos..." -ForegroundColor Yellow
    $status = & $ts status 2>&1 | Out-String
    $needsUp = ($status -match 'Logged out') -or ($LASTEXITCODE -ne 0)
    if (-not $needsUp) {
        $needsUp = -not (Test-TcpOpen "192.168.1.7" 22 2500)
    }
    if ($needsUp) {
        $publicBase = $SessionServerUrl.TrimEnd('/')
        $adminPass = if ($env:CLOUDPS_ADMIN_PASSWORD) { $env:CLOUDPS_ADMIN_PASSWORD } else { "changeme" }
        try {
            $null = Invoke-WebRequest -Method Post -Uri "$publicBase/v1/admin/login" `
                -ContentType "application/json" -Body (@{ password = $adminPass } | ConvertTo-Json) `
                -SessionVariable adminSess -UseBasicParsing -TimeoutSec 20
            $reg = Invoke-RestMethod -Method Post -Uri "$publicBase/v1/devices/register" `
                -ContentType "application/json" `
                -Body (@{ label = "push-hop"; machine_id = "push-hop-$(hostname)" } | ConvertTo-Json) `
                -TimeoutSec 20
            $auth = @{ Authorization = "Bearer $($reg.token)" }
            $req = Invoke-WebRequest -Method Post -Uri "$publicBase/v1/sessions/request" `
                -Headers $auth -ContentType "application/json" -Body '{}' -UseBasicParsing -TimeoutSec 30
            $pending = $req.Content | ConvertFrom-Json
            if (-not $pending.lease_id) { throw "session request did not return lease_id" }
            Invoke-RestMethod -Method Post -Uri "$publicBase/v1/admin/leases/$($pending.lease_id)/approve" `
                -WebSession $adminSess -ContentType "application/json" -Body (@{ minutes = 45 } | ConvertTo-Json) `
                -TimeoutSec 90 | Out-Null
            Start-Sleep -Seconds 3
            $grant = (Invoke-WebRequest -Method Post -Uri "$publicBase/v1/sessions/request" `
                -Headers $auth -ContentType "application/json" -Body '{}' -UseBasicParsing -TimeoutSec 90).Content | ConvertFrom-Json
            if (-not $grant.tailscale.auth_key) { throw "grant missing Tailscale auth_key" }
            Write-Host "Joining Tailscale with session auth key (lease $($grant.lease_id))..."
            & $ts up --auth-key=$($grant.tailscale.auth_key) --reset --accept-routes --accept-dns=false --hostname=push-hop 2>&1 | Out-Null
            Start-Sleep -Seconds 6
        } catch {
            Write-Warning "Auto Tailscale hop failed: $($_.Exception.Message)"
        }
    }

    foreach ($h in (Get-ChromeboxHostCandidates $preferred)) {
        if (-not (Test-TcpOpen $h 22 3500)) { continue }
        Write-Host "  Port 22 open on ${h} after Tailscale — trying password login..."
        if (Test-ChromeboxSshLogin -TargetHost $h) {
            $env:CHROMEBOX_HOST = $h
            return $h
        }
    }
    throw "RELEASE ABORTED: Chromebox SSH login still failed (wrong password or unreachable). Fix LAN/Tailscale/password, then retry. No version bump, no build."
}

# Release must prove Chromebox SSH login BEFORE bumping CMake / building / publishing.
if ($IsRelease) {
    $null = Ensure-ChromeboxReachableForRelease
}

function Get-CMakeAppVersion {
    $cmakeLists = Join-Path $RepoRoot "CMakeLists.txt"
    $maj = "1"; $min = "10"; $pat = "1"
    if (Test-Path $cmakeLists) {
        $cmakeText = Get-Content $cmakeLists -Raw
        if ($cmakeText -match 'CHIAKI_VERSION_MAJOR\s+(\d+)') { $maj = $Matches[1] }
        if ($cmakeText -match 'CHIAKI_VERSION_MINOR\s+(\d+)') { $min = $Matches[1] }
        if ($cmakeText -match 'CHIAKI_VERSION_PATCH\s+(\d+)') { $pat = $Matches[1] }
    }
    return "$maj.$min.$pat"
}

function Set-SourceAppVersion([string]$Version) {
    # Keep CMake + Windows VERSIONINFO (chiaking.rc via .rc.in) in sync with package AppVersion.
    # Explorer "File version" and the in-app corner label both come from CHIAKI_VERSION at compile time.
    $clean = ($Version -replace '[^0-9.].*', '').Trim('.')
    $parts = $clean.Split('.')
    while ($parts.Count -lt 3) { $parts += "0" }
    $maj = [string]([int]$parts[0]); $min = [string]([int]$parts[1]); $pat = [string]([int]$parts[2])
    $cmakeLists = Join-Path $RepoRoot "CMakeLists.txt"
    if (-not (Test-Path $cmakeLists)) { throw "Missing $cmakeLists" }
    $text = Get-Content $cmakeLists -Raw
    $orig = $text
    $text = [regex]::Replace($text, '(?m)^(set\(CHIAKI_VERSION_MAJOR)\s+\d+(\))', "`$1 $maj`$2")
    $text = [regex]::Replace($text, '(?m)^(set\(CHIAKI_VERSION_MINOR)\s+\d+(\))', "`$1 $min`$2")
    $text = [regex]::Replace($text, '(?m)^(set\(CHIAKI_VERSION_PATCH)\s+\d+(\))', "`$1 $pat`$2")
    if ($text -eq $orig) {
        $cur = Get-CMakeAppVersion
        if ($cur -eq "$maj.$min.$pat") {
            Write-Host "CMake CHIAKI_VERSION already $cur"
            return
        }
        throw "Failed to update CHIAKI_VERSION_* in CMakeLists.txt (still $cur, wanted $maj.$min.$pat)"
    }
    # UTF-8 without BOM — a BOM breaks some CMake parses on Windows.
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($cmakeLists, $text, $utf8)
    Write-Host "Synced CMake CHIAKI_VERSION -> $maj.$min.$pat (Windows File version + UI)" -ForegroundColor Magenta

    # Keep checked-in chiaking.rc aligned for editors; cmake configure regenerates it from .rc.in.
    $rcPath = Join-Path $RepoRoot "gui\chiaking.rc"
    if (Test-Path $rcPath) {
        $rc = Get-Content $rcPath -Raw
        $rc = [regex]::Replace($rc, '(?m)^#define VER_FILEVERSION\s+.*$', "#define VER_FILEVERSION             $maj,$min,$pat,0")
        $rc = [regex]::Replace($rc, '(?m)^#define VER_FILEVERSION_STR\s+.*$', "#define VER_FILEVERSION_STR         `"$maj.$min.$pat.0\0`"")
        $rc = [regex]::Replace($rc, '(?m)^#define VER_PRODUCTVERSION\s+.*$', "#define VER_PRODUCTVERSION          $maj,$min,$pat,0")
        $rc = [regex]::Replace($rc, '(?m)^#define VER_PRODUCTVERSION_STR\s+.*$', "#define VER_PRODUCTVERSION_STR      `"$maj.$min.$pat.0\0`"")
        [System.IO.File]::WriteAllText($rcPath, $rc, $utf8)
    }
}

function Get-RemotePs5CloudVersion([string]$url) {
    try {
        $resp = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 20
        $doc = $resp.Content | ConvertFrom-Json
        if ($doc.update -and $doc.update.version) { return ([string]$doc.update.version).Trim() }
        if ($doc.version -and "$($doc.version)" -match '^\d+\.\d+') { return ([string]$doc.version).Trim() }
    } catch {
        Write-Warning "Could not read live ps5cloud.json version: $($_.Exception.Message)"
    }
    return $null
}

function Get-NextPatchVersion([string]$current) {
    $clean = ($current -replace '[^0-9.].*', '').Trim('.')
    if (-not $clean) { $clean = "0.0.0" }
    $parts = $clean.Split('.')
    while ($parts.Count -lt 3) { $parts += "0" }
    $maj = [int]$parts[0]; $min = [int]$parts[1]; $pat = [int]$parts[2]
    $pat++
    return "$maj.$min.$pat"
}

function Publish-ClientFilesToChromebox {
    param(
        [Parameter(Mandatory = $true)][string]$ZipPath,
        [Parameter(Mandatory = $true)][string]$ManifestPath,
        [Parameter(Mandatory = $true)][string]$VersionedZipName
    )
    $hostName = if ($env:CHROMEBOX_HOST) { $env:CHROMEBOX_HOST } else { "192.168.1.7" }
    $remoteDir = if ($env:CHROMEBOX_REMOTE_DIR) { $env:CHROMEBOX_REMOTE_DIR } else { "/opt/cloudps" }
    if (-not $env:CHROMEBOX_SSH_PASS) {
        # Release preflight normally already collected + verified this; keep a fallback for callers.
        Request-ChromeboxSshPassword
        if (-not (Test-ChromeboxSshLogin -TargetHost $hostName)) {
            throw "Chromebox SSH login failed for root@$hostName — upload aborted"
        }
    }

    # Write a temp .py file — `python -c` via PowerShell strips quotes and breaks the script.
    $env:CHROMEBOX_HOST = $hostName
    $env:CHROMEBOX_REMOTE_DIR = $remoteDir
    $env:CLOUDPS_UPLOAD_ZIP = $ZipPath
    $env:CLOUDPS_UPLOAD_MANIFEST = $ManifestPath
    $env:CLOUDPS_UPLOAD_VERSIONED_NAME = $VersionedZipName
    $indexLocal = Join-Path $ClientFiles "index.html"
    if (Test-Path $indexLocal) { $env:CLOUDPS_UPLOAD_INDEX = $indexLocal }
    $pyFile = Join-Path $env:TEMP ("cloudps-upload-client-{0}.py" -f [guid]::NewGuid().ToString("n"))
    $pyBody = @'
import os
import pathlib
import re
import sys

try:
    import paramiko
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--user", "paramiko"])
    import paramiko

KEEP_VERSIONED = 1
VERSIONED_RE = re.compile(r"^cloudps-share-(\d+)\.(\d+)\.(\d+)\.zip$")

host = os.environ.get("CHROMEBOX_HOST", "192.168.1.7")
password = os.environ["CHROMEBOX_SSH_PASS"]
remote = os.environ.get("CHROMEBOX_REMOTE_DIR", "/opt/cloudps").rstrip("/")
client_files = f"{remote}/client-files"
zip_path = pathlib.Path(os.environ["CLOUDPS_UPLOAD_ZIP"])
manifest_path = pathlib.Path(os.environ["CLOUDPS_UPLOAD_MANIFEST"])
versioned_name = os.environ["CLOUDPS_UPLOAD_VERSIONED_NAME"]
files = [
    (zip_path, f"{client_files}/cloudps-share.zip"),
    (zip_path, f"{client_files}/{versioned_name}"),
    (manifest_path, f"{client_files}/update-manifest.json"),
]
client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(host, username="root", password=password, timeout=25)
client.exec_command(f"mkdir -p {client_files}")
sftp = client.open_sftp()
for local, rem in files:
    print(f"upload {local.name} -> {rem} ({local.stat().st_size / 1e6:.1f} MB)", flush=True)
    sftp.put(str(local), rem)

# Keep only the newest versioned archive (cloudps-share-X.Y.Z.zip).
# Leave cloudps-share.zip / manifest / index / logo alone.
versioned = []
for name in sftp.listdir(client_files):
    m = VERSIONED_RE.match(name)
    if not m:
        continue
    ver = tuple(int(x) for x in m.groups())
    versioned.append((ver, name))
versioned.sort(key=lambda item: item[0], reverse=True)
keep_list = versioned[:KEEP_VERSIONED]
keep = {name for _, name in keep_list}
for ver, name in versioned[KEEP_VERSIONED:]:
    rem = f"{client_files}/{name}"
    print(f"prune old version {name} (keep {KEEP_VERSIONED})", flush=True)
    sftp.remove(rem)

# versions.json records the single retained build (download page shows current only).
import json
from datetime import datetime, timezone
versions_doc = {
    "current": ".".join(str(x) for x in keep_list[0][0]) if keep_list else "",
    "updatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "versions": [
        {
            "version": ".".join(str(x) for x in ver),
            "file": name,
            "url": name,
        }
        for ver, name in keep_list
    ],
}
versions_local = pathlib.Path(os.environ.get("TEMP", "/tmp")) / "cloudps-versions.json"
versions_local.write_text(json.dumps(versions_doc, indent=2) + "\n", encoding="utf-8")
sftp.put(str(versions_local), f"{client_files}/versions.json")
print(f"wrote versions.json ({len(keep_list)} entries)", flush=True)

# Keep download page in sync when present locally
index_local = pathlib.Path(os.environ.get("CLOUDPS_UPLOAD_INDEX", ""))
if index_local.is_file():
    print(f"upload {index_local.name} -> {client_files}/index.html", flush=True)
    sftp.put(str(index_local), f"{client_files}/index.html")

kept = ", ".join(name for _, name in keep_list) if keep_list else "(none)"
print(f"versioned zips kept ({len(keep)}): {kept}", flush=True)
sftp.close()
client.close()
print("chromebox client-files upload ok", flush=True)
'@
    try {
        Set-Content -Path $pyFile -Value $pyBody -Encoding UTF8
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        python $pyFile
        $code = $LASTEXITCODE
        $ErrorActionPreference = $prev
    } finally {
        Remove-Item -Force $pyFile -ErrorAction SilentlyContinue
        Remove-Item Env:CHROMEBOX_SSH_PASS -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDPS_UPLOAD_ZIP -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDPS_UPLOAD_MANIFEST -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDPS_UPLOAD_VERSIONED_NAME -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDPS_UPLOAD_INDEX -ErrorAction SilentlyContinue
    }
    if ($code -ne 0) { throw "Chromebox client-files upload failed (exit $code)" }
}

function Get-GitHubButtonConfigTokenPath {
    return (Join-Path $RepoRoot ".github\token.txt")
}

function Ensure-GitHubButtonConfigTokenFile {
    <#
      If .github/token.txt is missing or has no real PAT, create/refresh a stub
      at that exact path so the operator can paste a token. File is gitignored.
    #>
    $tokenPath = Get-GitHubButtonConfigTokenPath
    $githubDir = Split-Path $tokenPath -Parent
    New-Item -ItemType Directory -Force -Path $githubDir | Out-Null

    $stub = @"
# Paste your GitHub PAT on the next line (ghp_… or github_pat_…).
# Needs Contents: Read and write on baraibrothers/Button-config.
# This file is gitignored (.github/token.txt) — never commit it.
# Target: https://raw.githubusercontent.com/baraibrothers/Button-config/refs/heads/main/ps5cloud.json

"@

    $exists = Test-Path $tokenPath
    $raw = if ($exists) { Get-Content -Path $tokenPath -Raw -ErrorAction SilentlyContinue } else { $null }
    $hasPat = $false
    if ($raw) {
        foreach ($line in ($raw -split "`r?`n")) {
            $line = ($line).Trim()
            if (-not $line -or $line.StartsWith("#")) { continue }
            if ($line -match '^(ghp_|github_pat_)' -or $line -match '(?i)^(?:token|github_token|pat)\s*=\s*.+') {
                $hasPat = $true
                break
            }
            # Non-comment non-empty line counts as "user pasted something"
            $hasPat = $true
            break
        }
    }

    if (-not $exists) {
        [System.IO.File]::WriteAllText($tokenPath, $stub)
        Write-Host ""
        Write-Host "CREATED $tokenPath" -ForegroundColor Yellow
        Write-Host "  Paste a GitHub PAT into that file, then re-run Release." -ForegroundColor Yellow
        Write-Host "  File is gitignored — will not be committed." -ForegroundColor Yellow
        return $false
    }

    if (-not $hasPat) {
        # Keep file, rewrite stub so instructions are visible (empty / comments-only).
        [System.IO.File]::WriteAllText($tokenPath, $stub)
        Write-Host ""
        Write-Host "EMPTY TOKEN: $tokenPath has no PAT yet." -ForegroundColor Yellow
        Write-Host "  Paste a GitHub PAT into that file, then re-run Release." -ForegroundColor Yellow
        Write-Host "  File is gitignored — will not be committed." -ForegroundColor Yellow
        return $false
    }
    return $true
}

function Get-GitHubButtonConfigToken {
    $null = Ensure-GitHubButtonConfigTokenFile
    $tokenPath = Get-GitHubButtonConfigTokenPath
    if (Test-Path $tokenPath) {
        $t = (Get-Content -Path $tokenPath -Raw -ErrorAction SilentlyContinue)
        if ($t) {
            $t = $t.Trim()
            # Allow "token=..." or bare PAT lines; ignore comments
            foreach ($line in ($t -split "`r?`n")) {
                $line = $line.Trim()
                if (-not $line -or $line.StartsWith("#")) { continue }
                if ($line -match '^(ghp_|github_pat_)') { return $line }
                if ($line -match '(?i)^(?:token|github_token|pat)\s*=\s*(.+)$') { return $Matches[1].Trim() }
                # Ignore placeholder example text
                if ($line -match 'REPLACE_ME|YOUR_TOKEN') { continue }
                return $line
            }
        }
    }
    foreach ($envName in @("BUTTON_CONFIG_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")) {
        $v = [Environment]::GetEnvironmentVariable($envName)
        if ($v -and $v.Trim()) { return $v.Trim() }
    }
    return $null
}

function Publish-Ps5CloudJsonToGitHub {
    param(
        [Parameter(Mandatory = $true)][string]$JsonBody,
        [Parameter(Mandatory = $true)][string]$AppVersion,
        [string]$Owner = "baraibrothers",
        [string]$Repo = "Button-config",
        [string]$Path = "ps5cloud.json",
        [string]$Branch = "main"
    )
    $tokenPath = Get-GitHubButtonConfigTokenPath
    $token = Get-GitHubButtonConfigToken
    if (-not $token) {
        Write-Host ""
        Write-Host "GitHub push SKIPPED: no usable token in $tokenPath (or env)." -ForegroundColor Yellow
        Write-Host "  1) Open $tokenPath" -ForegroundColor Yellow
        Write-Host "  2) Paste a PAT with contents:write on $Owner/$Repo" -ForegroundColor Yellow
        Write-Host "  3) Re-run Release (Testing N)" -ForegroundColor Yellow
        Write-Host "Target: https://raw.githubusercontent.com/$Owner/$Repo/refs/heads/$Branch/$Path" -ForegroundColor Yellow
        return $false
    }

    # Prefer curl.exe. Also never interpolate "?ref=..." into a PowerShell double-quoted
    # string next to a variable — Windows PowerShell can mangle '?' and yield
    # "Invalid URI: The hostname could not be parsed" / curl Bad hostname.
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if (-not $curl) {
        Write-Warning "curl.exe not found — cannot push ps5cloud.json to GitHub"
        return $false
    }

    $apiBase = "https://api.github.com/repos/$Owner/$Repo/contents/$Path"
    $getOut = Join-Path $env:TEMP ("cloudps-gh-get-{0}.json" -f [guid]::NewGuid().ToString("n"))
    $putOut = Join-Path $env:TEMP ("cloudps-gh-put-{0}.json" -f [guid]::NewGuid().ToString("n"))
    $bodyFile = Join-Path $env:TEMP ("cloudps-gh-body-{0}.json" -f [guid]::NewGuid().ToString("n"))

    try {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $getUrl = '{0}?ref={1}' -f $apiBase, $Branch
        $getCode = & curl.exe -sS -o $getOut -w "%{http_code}" `
            -H "Authorization: Bearer $token" `
            -H "Accept: application/vnd.github+json" `
            -H "User-Agent: cloudps-build-chiaki-share" `
            -H "X-GitHub-Api-Version: 2022-11-28" `
            --url $getUrl
        $ErrorActionPreference = $prev

        $existingSha = $null
        if ($getCode -eq "200") {
            $existing = Get-Content -Raw $getOut | ConvertFrom-Json
            $existingSha = $existing.sha
        } elseif ($getCode -ne "404") {
            $msg = $null
            try { $msg = (Get-Content -Raw $getOut | ConvertFrom-Json).message } catch { }
            Write-Warning "GitHub GET $Path failed (HTTP $getCode): $msg"
            Write-Host "Manual fallback: paste the JSON above into $Owner/$Repo/$Path" -ForegroundColor Yellow
            return $false
        }

        $bytes = [System.Text.Encoding]::UTF8.GetBytes(($JsonBody.Trim() + "`n"))
        $contentB64 = [Convert]::ToBase64String($bytes)
        $payload = [ordered]@{
            message = "chore(cloudps): publish ps5cloud.json $AppVersion"
            content = $contentB64
            branch  = $Branch
        }
        if ($existingSha) { $payload.sha = $existingSha }
        # ASCII JSON body file for curl --data-binary
        [System.IO.File]::WriteAllText($bodyFile, (($payload | ConvertTo-Json -Compress)))

        Write-Host "Pushing ps5cloud.json $AppVersion to $Owner/$Repo ($Branch)..." -ForegroundColor Magenta
        $ErrorActionPreference = "Continue"
        $putCode = & curl.exe -sS -o $putOut -w "%{http_code}" -X PUT `
            -H "Authorization: Bearer $token" `
            -H "Accept: application/vnd.github+json" `
            -H "User-Agent: cloudps-build-chiaki-share" `
            -H "X-GitHub-Api-Version: 2022-11-28" `
            -H "Content-Type: application/json" `
            --data-binary "@$bodyFile" `
            --url $apiBase
        $ErrorActionPreference = $prev

        if ($putCode -ne "200" -and $putCode -ne "201") {
            $msg = $null
            try { $msg = (Get-Content -Raw $putOut | ConvertFrom-Json).message } catch { }
            Write-Warning "GitHub PUT $Path failed (HTTP $putCode): $msg"
            Write-Host "Manual fallback: paste the JSON above into $Owner/$Repo/$Path" -ForegroundColor Yellow
            return $false
        }

        $resp = Get-Content -Raw $putOut | ConvertFrom-Json
        $html = $resp.content.html_url
        Write-Host "GitHub updated: $html" -ForegroundColor Green
        Write-Host "Raw URL: https://raw.githubusercontent.com/$Owner/$Repo/refs/heads/$Branch/$Path" -ForegroundColor Green
        return $true
    } finally {
        Remove-Item -Force $getOut, $putOut, $bodyFile -ErrorAction SilentlyContinue
    }
}

# Resolve package version early (release bumps from live JSON).
if (-not $AppVersion) {
    if ($IsRelease) {
        $liveVer = Get-RemotePs5CloudVersion $ConfigUrl
        if (-not $liveVer) {
            # Prefer /refs/heads/main/ if /main/ failed or lagged
            $liveVer = Get-RemotePs5CloudVersion "https://raw.githubusercontent.com/baraibrothers/Button-config/refs/heads/main/ps5cloud.json"
        }
        if ($liveVer) {
            $AppVersion = Get-NextPatchVersion $liveVer
            Write-Host "Live ps5cloud.json update.version=$liveVer -> release AppVersion=$AppVersion" -ForegroundColor Magenta
        } else {
            $AppVersion = Get-NextPatchVersion (Get-CMakeAppVersion)
            Write-Warning "Using next patch from CMake as AppVersion=$AppVersion (live JSON unavailable)"
        }
    } else {
        $AppVersion = Get-CMakeAppVersion
        Write-Host "Testing package version (CMake): $AppVersion"
    }
}

# Embed AppVersion into CMake / Windows VERSIONINFO before compile so Explorer
# "File version" and Qt.application.version match the release package.
if ($AppVersion) {
    Set-SourceAppVersion $AppVersion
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
$autoUpdateSrc = Join-Path $PSScriptRoot "cloudps-auto-update.ps1"
if (Test-Path $autoUpdateSrc) {
    Copy-Item $autoUpdateSrc (Join-Path $OutDir "cloudps-auto-update.ps1") -Force
}

# Local version stamp for auto-update comparisons (resolved earlier for release bump).
Set-Content -Path (Join-Path $OutDir "version.txt") -Value $AppVersion -Encoding ASCII
Write-Host "Package version: $AppVersion"

# Optional .bat launchers live under tools/ so customers open CloudPS.exe at the root.
$ToolsDir = Join-Path $OutDir "tools"
New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
# Bat is in tools/; APPDIR is the package root (EXE + helper scripts).
$batAppDirPreamble = @"
@echo off
setlocal
for %%I in ("%~dp0..") do set "APPDIR=%%~fI"
cd /d "%APPDIR%"
"@

if ($StaticSessionUrl) {
    $launcherNormal = @"
$batAppDirPreamble
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APPDIR%\ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
start "" "%APPDIR%\CloudPS.exe" --session-server "$SessionServerUrl" %*
"@
    $launcherGl = @"
$batAppDirPreamble
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APPDIR%\ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
start "" "%APPDIR%\CloudPS.exe" --opengl --session-server "$SessionServerUrl" %*
"@
    $readmeSessionLine = "Session server (static): $SessionServerUrl"
} else {
    # Dynamic: auto-update from ps5cloud.json, then launch with resolved session URL.
    $launcherNormal = @"
$batAppDirPreamble
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APPDIR%\ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
echo Checking for CloudPS updates...
set "SESSION_URL_FILE=%TEMP%\cloudps-session-url.txt"
del /q "%SESSION_URL_FILE%" 2>nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APPDIR%\cloudps-auto-update.ps1" -AppDir "%APPDIR%" -ConfigUrl "$ConfigUrl" -FallbackSessionUrl "$SessionServerUrl" -OutSessionFile "%SESSION_URL_FILE%"
if errorlevel 1 (
  echo Update/config step failed — trying launch with fallback URL.
  set "SESSION_URL=$SessionServerUrl"
) else (
  set /p SESSION_URL=<"%SESSION_URL_FILE%"
)
del /q "%SESSION_URL_FILE%" 2>nul
if not defined SESSION_URL set "SESSION_URL=$SessionServerUrl"
echo Session server: %SESSION_URL%
start "" "%APPDIR%\CloudPS.exe" --session-server "%SESSION_URL%" %*
"@
    $launcherGl = @"
$batAppDirPreamble
echo Preparing Tailscale (approve UAC if prompted)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APPDIR%\ensure-tailscale.ps1"
if errorlevel 1 (
  echo Tailscale setup failed. Install from https://tailscale.com/download then retry.
  pause
  exit /b 1
)
echo Checking for CloudPS updates...
set "SESSION_URL_FILE=%TEMP%\cloudps-session-url.txt"
del /q "%SESSION_URL_FILE%" 2>nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APPDIR%\cloudps-auto-update.ps1" -AppDir "%APPDIR%" -ConfigUrl "$ConfigUrl" -FallbackSessionUrl "$SessionServerUrl" -OutSessionFile "%SESSION_URL_FILE%"
if errorlevel 1 (
  echo Update/config step failed — trying launch with fallback URL.
  set "SESSION_URL=$SessionServerUrl"
) else (
  set /p SESSION_URL=<"%SESSION_URL_FILE%"
)
del /q "%SESSION_URL_FILE%" 2>nul
if not defined SESSION_URL set "SESSION_URL=$SessionServerUrl"
echo Session server: %SESSION_URL%
start "" "%APPDIR%\CloudPS.exe" --opengl --session-server "%SESSION_URL%" %*
"@
    $readmeSessionLine = @"
Session server + auto-update: resolved at launch from
  $ConfigUrl
Fallback if offline: $SessionServerUrl
Package version: $AppVersion
"@
}

Set-Content -Path (Join-Path $ToolsDir "CloudPS.bat") -Value $launcherNormal -Encoding ASCII
Set-Content -Path (Join-Path $ToolsDir "CloudPS-OpenGL.bat") -Value $launcherGl -Encoding ASCII
# Do not leave root .bat next to the EXE (customers click those instead of CloudPS.exe).
Remove-Item -LiteralPath (Join-Path $OutDir "CloudPS.bat"), (Join-Path $OutDir "CloudPS-OpenGL.bat") -Force -ErrorAction SilentlyContinue

$readme = @"
CloudPS managed PlayStation client
============================
$readmeSessionLine

Launch:
  CloudPS.exe           (recommended — double-click this)

Optional helpers (tools\ folder only):
  tools\CloudPS.bat           (Tailscale + update script, then EXE)
  tools\CloudPS-OpenGL.bat    (same, forces OpenGL)

CloudPS.exe handles updates and the session server URL on its own.
Use the tools\ .bat files only if you need the PowerShell helper path
(e.g. OpenGL fallback).

Edit cloudps.* / update.* in Button-config ps5cloud.json to change endpoints
or publish a new client version without touching every PC by hand.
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

$sha = $null
$zipBytes = 0
$manifestPath = Join-Path $ClientFiles "update-manifest.json"
$ps5cloudOutPath = Join-Path $RepoRoot "dist\ps5cloud.release.json"
$versionedZipName = "cloudps-share-$AppVersion.zip"

if (-not $SkipZip) {
    # Replace final zip atomically when possible; retry if antivirus / explorer / prior upload holds the file.
    $replaced = $false
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        try {
            if (Test-Path $ShareZip) {
                Write-Host "Removing old zip: $ShareZip (attempt $attempt)"
                Remove-Item -LiteralPath $ShareZip -Force -ErrorAction Stop
                Write-Host "Old zip deleted."
            }
            Rename-Item -LiteralPath $ZipStaged -NewName (Split-Path $ShareZip -Leaf) -ErrorAction Stop
            $replaced = $true
            break
        } catch {
            if ($attempt -ge 8) {
                Write-Warning "Direct replace failed ($($_.Exception.Message)); copying staged zip over target."
                Copy-Item -LiteralPath $ZipStaged -Destination $ShareZip -Force
                Remove-Item -LiteralPath $ZipStaged -Force -ErrorAction SilentlyContinue
                $replaced = $true
                break
            }
            Start-Sleep -Seconds (2 * $attempt)
        }
    }
    if (-not $replaced) { throw "Could not finalize $ShareZip" }
    Write-Host "Wrote $ShareZip"

    $sha = (Get-FileHash -Algorithm SHA256 -Path $ShareZip).Hash.ToLowerInvariant()
    $zipBytes = (Get-Item $ShareZip).Length

    if ($IsRelease) {
        # Mirror manifest for auto-update fallback (served by client-dist / Oracle /download/).
        $manifest = [ordered]@{
            version            = $AppVersion
            packageUrl         = ($SessionServerUrl.TrimEnd('/') + "/download/cloudps-share.zip")
            packageSha256      = $sha
            packageSizeBytes   = $zipBytes
            sessionServerUrl   = $SessionServerUrl.TrimEnd('/')
            publishedAt        = (Get-Date).ToUniversalTime().ToString("o")
            configUrlHint      = $ConfigUrl
        }
        $manifestJson = ($manifest | ConvertTo-Json -Depth 5)
        # UTF-8 without BOM — BOM broke some clients reading update-manifest.json
        [System.IO.File]::WriteAllText($manifestPath, $manifestJson + "`n")
        Write-Host "Wrote $manifestPath"

        $versionedLocal = Join-Path $ClientFiles $versionedZipName
        Copy-Item $ShareZip $versionedLocal -Force
        Write-Host "Wrote versioned zip: $versionedLocal"

        # Local mirror: keep only the newest versioned archive
        $localVersioned = @(Get-ChildItem -Path $ClientFiles -Filter "cloudps-share-*.zip" -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^cloudps-share-\d+\.\d+\.\d+\.zip$' } |
            Sort-Object {
                if ($_.Name -match '^cloudps-share-(\d+)\.(\d+)\.(\d+)\.zip$') {
                    [version]"$($Matches[1]).$($Matches[2]).$($Matches[3])"
                } else { [version]"0.0.0" }
            } -Descending)
        foreach ($old in $localVersioned | Select-Object -Skip 1) {
            Write-Host "Prune local old version: $($old.Name)"
            Remove-Item -LiteralPath $old.FullName -Force -ErrorAction SilentlyContinue
        }

        Write-Host ""
        Write-Host "Uploading client package to Chromebox (release)..." -ForegroundColor Magenta
        Publish-ClientFilesToChromebox -ZipPath $ShareZip -ManifestPath $manifestPath -VersionedZipName $versionedZipName
    } else {
        Write-Host "Testing mode: skipped update-manifest.json and Chromebox upload." -ForegroundColor Yellow
        if (Test-Path $manifestPath) {
            Write-Host "Leaving existing $manifestPath untouched."
        }
    }
}

$OutDirAbs = (Resolve-Path $OutDir).Path
$ShareZipAbs = if (-not $SkipZip -and (Test-Path $ShareZip)) { (Resolve-Path $ShareZip).Path } else { $ShareZip }
$marker = Join-Path $RepoRoot "dist\last-chiaki-share-locations.txt"
New-Item -ItemType Directory -Force -Path (Split-Path $marker -Parent) | Out-Null
$markerLines = @(
    "MODE=$(if ($IsRelease) { 'release' } else { 'testing' })"
    "VERSION=$AppVersion"
    "NEW_BUILD=$OutDirAbs"
    "ZIP=$ShareZipAbs"
)
if ($sha) { $markerLines += "SHA256=$sha" }
$markerLines | Set-Content -Path $marker -Encoding ASCII

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host " NEW BUILD LOCATION:" -ForegroundColor Green
Write-Host "   $OutDirAbs" -ForegroundColor Yellow
if (-not $SkipZip) {
    Write-Host " ZIP LOCATION:" -ForegroundColor Green
    Write-Host "   $ShareZipAbs" -ForegroundColor Yellow
}
Write-Host " MODE: $(if ($IsRelease) { 'RELEASE' } else { 'TESTING' })" -ForegroundColor $(if ($IsRelease) { "Magenta" } else { "Yellow" })
Write-Host " VERSION: $AppVersion" -ForegroundColor Yellow
Write-Host "============================================================" -ForegroundColor Green

if ($IsRelease -and $sha) {
    $ps5cloud = [ordered]@{
        version = 1
        cloudps = [ordered]@{
            enabled          = $true
            sessionServerUrl = $SessionServerUrl.TrimEnd('/')
            downloadUrl      = ($SessionServerUrl.TrimEnd('/') + "/download/")
            captureUrl       = ($SessionServerUrl.TrimEnd('/') + "/capture/")
        }
        update = [ordered]@{
            enabled            = $true
            version            = $AppVersion
            channel            = "stable"
            mandatory          = $true
            packageUrl         = ($SessionServerUrl.TrimEnd('/') + "/download/cloudps-share.zip")
            packageSha256      = $sha
            packageSizeBytes   = $zipBytes
            minLauncherVersion = "1.0.0"
            releaseNotes       = "CloudPS $AppVersion"
            checkUrl           = "https://raw.githubusercontent.com/baraibrothers/Button-config/main/ps5cloud.json"
        }
    }
    $ps5cloudJson = ($ps5cloud | ConvertTo-Json -Depth 6)
    # UTF-8 without BOM for GitHub + clients
    [System.IO.File]::WriteAllText($ps5cloudOutPath, $ps5cloudJson.Trim() + "`n")
    Write-Host ""
    Write-Host "======== ps5cloud.json (release) ========" -ForegroundColor Magenta
    Write-Host $ps5cloudJson
    Write-Host "======== saved: $ps5cloudOutPath ========" -ForegroundColor Magenta
    Write-Host ""
    $pushed = Publish-Ps5CloudJsonToGitHub -JsonBody $ps5cloudJson -AppVersion $AppVersion
    if (-not $pushed) {
        Write-Host "Manual fallback: paste the JSON above into Button-config/ps5cloud.json" -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "Chromebox now has:" -ForegroundColor Cyan
    Write-Host "  /opt/cloudps/client-files/cloudps-share.zip"
    Write-Host "  /opt/cloudps/client-files/$versionedZipName"
    Write-Host "  /opt/cloudps/client-files/update-manifest.json"
} elseif ($IsTesting) {
    Write-Host ""
    Write-Host "Testing build ready. Launch: $OutDirAbs\CloudPS.exe  (optional: tools\CloudPS.bat)" -ForegroundColor Yellow
    Write-Host "No Chromebox upload and no ps5cloud.json to publish."
}

Write-Host "Log: $ChiakiShareLog"
try { Stop-Transcript | Out-Null } catch { }

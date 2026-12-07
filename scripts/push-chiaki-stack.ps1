<#
.SYNOPSIS
  Push the chiaki-ps5 Portainer stack to the Chromebox (session-server + client-dist).

.DESCRIPTION
  Keeps every container for this job under one compose project / Portainer stack: chiaki-ps5.
  Syncs sources to /opt/chiaki-ps5 and runs: docker compose -p chiaki-ps5 up -d --build

  Prefer SSH keys. For password auth on Windows use:
    $env:CHROMEBOX_SSH_PASS = '***'
    python .\scripts\push-chiaki-stack.py
#>
[CmdletBinding()]
param(
    [string]$HostName = "192.168.1.7",
    [string]$User = "root",
    [string]$RemoteDir = "/opt/chiaki-ps5",
    [string]$StackName = "chiaki-ps5",
    [switch]$PrepareWheels,
    [switch]$BuildClient,
    [switch]$UsePython,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

if ($PrepareWheels) {
    & (Join-Path $PSScriptRoot "prepare-session-server-wheels.ps1")
}
if ($BuildClient) {
    & (Join-Path $PSScriptRoot "build-chiaki-share.ps1")
}

# Windows password path → Python helper (paramiko)
if ($UsePython -or $env:CHROMEBOX_SSH_PASS) {
    if ($DryRun) {
        Write-Host "[dry-run] python scripts/push-chiaki-stack.py"
        exit 0
    }
    $env:CHROMEBOX_HOST = $HostName
    $env:CHROMEBOX_REMOTE_DIR = $RemoteDir
    $env:CHIAKI_STACK_NAME = $StackName
    & python (Join-Path $PSScriptRoot "push-chiaki-stack.py")
    exit $LASTEXITCODE
}

$StackLocal = Join-Path $RepoRoot "chiaki-stack"
$ServerLocal = Join-Path $RepoRoot "session-server"
$CaptureLocal = Join-Path $RepoRoot "auto_capture"
$Target = "{0}@{1}" -f $User, $HostName
Write-Host ("Stack push → {0}:{1} (project {2})" -f $Target, $RemoteDir, $StackName)

function Invoke-Remote([string]$Command) {
    if ($DryRun) { Write-Host "[dry-run] ssh $Target $Command"; return }
    & ssh -o StrictHostKeyChecking=accept-new $Target $Command
    if ($LASTEXITCODE -ne 0) { throw "Remote failed: $Command" }
}
function Copy-ToRemote([string]$Source, [string]$Dest) {
    if ($DryRun) { Write-Host "[dry-run] scp -r $Source ${Target}:$Dest"; return }
    & scp -o StrictHostKeyChecking=accept-new -r $Source "${Target}:$Dest"
    if ($LASTEXITCODE -ne 0) { throw "scp failed" }
}

$Staging = "/tmp/chiaki-ps5-staging"
Invoke-Remote "rm -rf '$Staging' && mkdir -p '$Staging' '$RemoteDir'"
Copy-ToRemote $StackLocal $Staging
Copy-ToRemote $ServerLocal $Staging
if (Test-Path $CaptureLocal) { Copy-ToRemote $CaptureLocal $Staging }

$remote = @"
set -e
STACK='$RemoteDir'
NAME='$StackName'
STAGING='$Staging'
if [ -f "`$STACK/.env" ]; then cp "`$STACK/.env" /tmp/chiaki-ps5.env.bak; fi
rsync -a --delete --exclude '.env' "`$STAGING/chiaki-stack/" "`$STACK/"
mkdir -p "`$STACK/session-server"
rsync -a --delete --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.venv' "`$STAGING/session-server/" "`$STACK/session-server/"
mkdir -p "`$STACK/auto_capture"
if [ -d "`$STAGING/auto_capture" ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '.venv' "`$STAGING/auto_capture/" "`$STACK/auto_capture/"
fi
if [ -f /tmp/chiaki-ps5.env.bak ]; then mv /tmp/chiaki-ps5.env.bak "`$STACK/.env"; fi
if [ ! -f "`$STACK/.env" ] && [ -f "`$STACK/.env.example" ]; then cp "`$STACK/.env.example" "`$STACK/.env"; fi
if [ ! -f "`$STACK/.env" ] && [ -f /opt/chiaki-session-server/.env ]; then cp /opt/chiaki-session-server/.env "`$STACK/.env"; fi
mkdir -p "`$STACK/client-files"
if [ -d /opt/chiaki-session-server ]; then (cd /opt/chiaki-session-server && docker compose down 2>/dev/null || true); fi
cd "`$STACK"
docker compose -p "`$NAME" up -d --build
docker compose -p "`$NAME" ps
rm -rf "`$STAGING"
"@

if ($DryRun) {
    Write-Host "[dry-run] docker compose -p $StackName up -d --build"
} else {
    Invoke-Remote $remote
    Start-Sleep -Seconds 4
    try {
        $h = Invoke-RestMethod "http://${HostName}:18080/health" -TimeoutSec 20
        Write-Host ("session-server: " + ($h | ConvertTo-Json -Compress))
    } catch { Write-Warning $_ }
    try {
        $null = Invoke-WebRequest "http://${HostName}:18081/" -UseBasicParsing -TimeoutSec 15
        Write-Host "client-dist: http://${HostName}:18081/"
    } catch { Write-Warning $_ }
}

Write-Host "Portainer stack: $StackName"
Write-Host "Admin UI:        http://${HostName}:18080/"
Write-Host "Client download: http://${HostName}:18081/"
Write-Host "PS5 capture:     http://${HostName}:18082/health"

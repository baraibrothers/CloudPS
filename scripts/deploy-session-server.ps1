<#
.SYNOPSIS
  Build and ship session-server to the Chromebox for Portainer/Docker Compose.

.DESCRIPTION
  Syncs session-server/ to the Chromebox over SSH/SCP and runs docker compose up --build.
  Never stores the Chromebox password in this repo.

  Auth options (first match wins):
    1. SSH key already loaded for root@host (recommended)
    2. Env CHROMEBOX_SSH_PASS used with sshpass/plink if available
    3. Interactive password prompt from OpenSSH

.PARAMETER HostName
  Chromebox SSH host (default 192.168.1.7)

.PARAMETER User
  SSH user (default root)

.PARAMETER RemoteDir
  Remote install path (default /opt/chiaki-session-server)

.PARAMETER SkipBuild
  Only sync files; do not run docker compose
#>
[CmdletBinding()]
param(
    [string]$HostName = "192.168.1.7",
    [string]$User = "root",
    [string]$RemoteDir = "/opt/chiaki-session-server",
    [switch]$SkipBuild,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$LocalDir = Join-Path $RepoRoot "session-server"

if (-not (Test-Path $LocalDir)) {
    throw "session-server directory not found at $LocalDir"
}

$Target = "{0}@{1}" -f $User, $HostName
Write-Host ("Deploy target: {0}:{1}" -f $Target, $RemoteDir)

function Invoke-Remote {
    param([string]$Command)
    if ($DryRun) {
        Write-Host "[dry-run] ssh $Target $Command"
        return
    }
    if ($env:CHROMEBOX_SSH_PASS) {
        # Prefer sshpass on PATH when password auth is explicitly provided via env.
        $sshpass = Get-Command sshpass -ErrorAction SilentlyContinue
        if ($sshpass) {
            & sshpass -e ssh -o StrictHostKeyChecking=accept-new $Target $Command
            if ($LASTEXITCODE -ne 0) { throw "Remote command failed: $Command" }
            return
        }
        Write-Warning "CHROMEBOX_SSH_PASS set but sshpass not found; falling back to interactive SSH."
    }
    & ssh -o StrictHostKeyChecking=accept-new $Target $Command
    if ($LASTEXITCODE -ne 0) { throw "Remote command failed: $Command" }
}

function Copy-ToRemote {
    param([string]$Source, [string]$Dest)
    if ($DryRun) {
        Write-Host "[dry-run] scp -r $Source ${Target}:$Dest"
        return
    }
    if ($env:CHROMEBOX_SSH_PASS) {
        $sshpass = Get-Command sshpass -ErrorAction SilentlyContinue
        if ($sshpass) {
            & sshpass -e scp -o StrictHostKeyChecking=accept-new -r $Source "${Target}:$Dest"
            if ($LASTEXITCODE -ne 0) { throw "scp failed" }
            return
        }
    }
    & scp -o StrictHostKeyChecking=accept-new -r $Source "${Target}:$Dest"
    if ($LASTEXITCODE -ne 0) { throw "scp failed" }
}

Write-Host "Ensuring remote directory..."
Invoke-Remote "mkdir -p '$RemoteDir'"

# Sync via temporary remote staging then atomic-ish replace of app files
$Staging = "/tmp/chiaki-session-server-staging"
Invoke-Remote "rm -rf '$Staging' && mkdir -p '$Staging'"
Write-Host "Copying session-server sources..."
Copy-ToRemote -Source $LocalDir -Dest $Staging

Invoke-Remote @"
set -e
mkdir -p '$RemoteDir'
# Preserve remote .env if present
if [ -f '$RemoteDir/.env' ]; then cp '$RemoteDir/.env' /tmp/chiaki-session.env.bak; fi
rsync -a --delete --exclude '.env' --exclude '*/__pycache__' --exclude '.pytest_cache' '$Staging/session-server/' '$RemoteDir/'
if [ -f /tmp/chiaki-session.env.bak ]; then mv /tmp/chiaki-session.env.bak '$RemoteDir/.env'; fi
if [ ! -f '$RemoteDir/.env' ] && [ -f '$RemoteDir/.env.example' ]; then cp '$RemoteDir/.env.example' '$RemoteDir/.env'; echo 'Created .env from example — edit ADMIN_PASSWORD and Tailscale keys'; fi
rm -rf '$Staging'
"@

if ($SkipBuild) {
    Write-Host "SkipBuild set; sync complete."
    exit 0
}

Write-Host "Building and starting container..."
Invoke-Remote "cd '$RemoteDir' && docker compose up -d --build"

Write-Host "Smoke health check..."
if ($DryRun) {
    Write-Host "[dry-run] curl http://${HostName}:18080/health"
} else {
    Start-Sleep -Seconds 3
    try {
        $health = Invoke-RestMethod -Uri "http://${HostName}:18080/health" -TimeoutSec 15
        Write-Host ("Health: " + ($health | ConvertTo-Json -Compress))
    } catch {
        Write-Warning "Health check failed (container may still be starting): $_"
        Write-Host "Check Portainer stack 'chiaki-session' or: ssh $Target 'docker compose -f $RemoteDir/docker-compose.yml ps'"
    }
}

Write-Host "Done. Admin UI: http://${HostName}:18080/"

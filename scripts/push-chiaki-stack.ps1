<#
.SYNOPSIS
  Push the CloudPS Portainer stack to the Chromebox (session-server + client-dist + ps5-capture).

.DESCRIPTION
  Keeps every container for this job under one compose project / Portainer stack: cloudps.
  Syncs sources to /opt/cloudps, removes old containers/images/legacy paths,
  rebuilds session-server + ps5-capture with --no-cache, then force-recreates containers.
  Keeps .env and the session-data volume (Tailscale/console DB).

  Builds install Python deps from PyPI online (compose build.network: host + Docker DNS).
  Password auth: prompts ONCE (or use $env:CHROMEBOX_SSH_PASS) and pushes via Python/paramiko.
#>
[CmdletBinding()]
param(
    [string]$HostName = "192.168.1.7",
    [string]$User = "root",
    [string]$RemoteDir = "/opt/cloudps",
    [string]$StackName = "cloudps",
    [switch]$BuildClient,
    [switch]$UsePython,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PublicBase = if ($env:CLOUDPS_PUBLIC_BASE) { $env:CLOUDPS_PUBLIC_BASE.TrimEnd('/') } else { "https://cloudps5.knightflix.in" }

if ($BuildClient) {
    & (Join-Path $PSScriptRoot "build-chiaki-share.ps1")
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

function Get-HostCandidates([string]$Preferred) {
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

function Ensure-ChromeboxSshHost([string]$Preferred) {
    $candidates = Get-HostCandidates $Preferred
    foreach ($h in $candidates) {
        if (Test-TcpOpen $h 22 2500) {
            Write-Host "SSH reachable: ${h}:22"
            return $h
        }
        Write-Host "SSH not open: ${h}:22"
    }

    # This PC is often on WiFi 192.168.0.x — Chromebox is on 192.168.1.0/24 via haos Tailscale subnet.
    $ts = Join-Path ${env:ProgramFiles} "Tailscale\tailscale.exe"
    if (-not (Test-Path $ts)) {
        throw "Chromebox SSH unreachable on $($candidates -join ', '). Install/join Tailscale (haos advertises 192.168.1.0/24) or set CHROMEBOX_HOST."
    }

    Write-Host "Trying Tailscale hop so 192.168.1.7 is routable via haos..."
    $status = & $ts status 2>&1 | Out-String
    $needsUp = ($status -match 'Logged out') -or ($LASTEXITCODE -ne 0)
    if (-not $needsUp) {
        # Already in; still missing route — force accept-routes with a short lease key.
        $needsUp = -not (Test-TcpOpen "192.168.1.7" 22 2500)
    }
    if ($needsUp) {
        $adminPass = if ($env:CLOUDPS_ADMIN_PASSWORD) { $env:CLOUDPS_ADMIN_PASSWORD } else { "changeme" }
        try {
            $login = Invoke-WebRequest -Method Post -Uri "$PublicBase/v1/admin/login" `
                -ContentType "application/json" -Body (@{ password = $adminPass } | ConvertTo-Json) `
                -SessionVariable adminSess -UseBasicParsing -TimeoutSec 20
            $reg = Invoke-RestMethod -Method Post -Uri "$PublicBase/v1/devices/register" `
                -ContentType "application/json" -Body (@{ label = "push-hop"; machine_id = "push-hop-$(hostname)" } | ConvertTo-Json) `
                -TimeoutSec 20
            $auth = @{ Authorization = "Bearer $($reg.token)" }
            try {
                $req = Invoke-WebRequest -Method Post -Uri "$PublicBase/v1/sessions/request" `
                    -Headers $auth -ContentType "application/json" -UseBasicParsing -TimeoutSec 30
                $pending = $req.Content | ConvertFrom-Json
            } catch {
                $stream = $_.Exception.Response.GetResponseStream()
                $pending = ([IO.StreamReader]::new($stream)).ReadToEnd() | ConvertFrom-Json
            }
            if (-not $pending.lease_id) { throw "session request did not return lease_id" }
            Invoke-RestMethod -Method Post -Uri "$PublicBase/v1/admin/leases/$($pending.lease_id)/approve" `
                -WebSession $adminSess -ContentType "application/json" -Body (@{ minutes = 45 } | ConvertTo-Json) `
                -TimeoutSec 30 | Out-Null
            $grant = (Invoke-WebRequest -Method Post -Uri "$PublicBase/v1/sessions/request" `
                -Headers $auth -ContentType "application/json" -UseBasicParsing -TimeoutSec 30).Content | ConvertFrom-Json
            if (-not $grant.tailscale.auth_key) { throw "grant missing Tailscale auth_key (approve first / configure dashboard key)" }
            Write-Host "Joining Tailscale with session auth key (lease $($grant.lease_id))..."
            & $ts up --auth-key=$($grant.tailscale.auth_key) --reset --accept-routes --accept-dns=false --hostname=push-hop 2>&1 | Out-Null
            Start-Sleep -Seconds 4
        } catch {
            Write-Warning "Auto Tailscale hop failed: $_"
        }
    }

    foreach ($h in (Get-HostCandidates $Preferred)) {
        if (Test-TcpOpen $h 22 3500) {
            Write-Host "SSH reachable after Tailscale: ${h}:22"
            return $h
        }
    }
    throw "Chromebox SSH still unreachable. Join Tailscale (accept haos 192.168.1.0/24) or use LAN, then retry."
}

$HostName = Ensure-ChromeboxSshHost $HostName

function Test-SshKeyAuth {
    # ssh writes "Permission denied" to stderr; with $ErrorActionPreference=Stop that
    # becomes a terminating NativeCommandError — swallow it and treat as "no key".
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $null = & ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new `
            -o PreferredAuthentications=publickey -o PubkeyAuthentication=yes `
            "${User}@${HostName}" "echo ok" 2>&1
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prev
    }
}

# Prefer password-once Python push when no key auth / when password already set
$usePy = [bool]$UsePython
if ($env:CHROMEBOX_SSH_PASS) {
    $usePy = $true
} elseif (-not (Test-SshKeyAuth)) {
    Write-Host "SSH key auth not available for ${User}@${HostName}."
    if (-not [Environment]::UserInteractive) {
        throw "Set CHROMEBOX_SSH_PASS for non-interactive push (no SSH key on ${User}@${HostName})."
    }
    Write-Host "Enter Chromebox password once (not stored in git):"
    $secure = Read-Host -AsSecureString "Password"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $env:CHROMEBOX_SSH_PASS = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    if (-not $env:CHROMEBOX_SSH_PASS) { throw "Password required for push" }
    $usePy = $true
}

if ($usePy) {
    if ($DryRun) {
        Write-Host "[dry-run] python scripts/push-chiaki-stack.py"
        exit 0
    }
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        throw "python not found (needed for single-password SSH push via paramiko)"
    }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    python -c "import paramiko" 2>$null
    $paramikoOk = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $prev
    if (-not $paramikoOk) {
        Write-Host "Installing paramiko..."
        python -m pip install --user paramiko
    }
    $env:CHROMEBOX_HOST = $HostName
    $env:CHROMEBOX_REMOTE_DIR = $RemoteDir
    $env:CHIAKI_STACK_NAME = $StackName
    & python (Join-Path $PSScriptRoot "push-chiaki-stack.py")
    $code = $LASTEXITCODE
    Remove-Item Env:CHROMEBOX_SSH_PASS -ErrorAction SilentlyContinue
    exit $code
}

$StackLocal = Join-Path $RepoRoot "chiaki-stack"
$ServerLocal = Join-Path $RepoRoot "session-server"
$CaptureLocal = Join-Path $RepoRoot "auto_capture"
$Target = "{0}@{1}" -f $User, $HostName
Write-Host ("Stack push (SSH key) → {0}:{1} (project {2})" -f $Target, $RemoteDir, $StackName)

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

$Staging = "/tmp/cloudps-staging"
Invoke-Remote "rm -rf '$Staging' && mkdir -p '$Staging' '$RemoteDir'"
Copy-ToRemote $StackLocal $Staging
Copy-ToRemote $ServerLocal $Staging
if (Test-Path $CaptureLocal) { Copy-ToRemote $CaptureLocal $Staging }

$remote = @"
set -e
STACK='$RemoteDir'
NAME='$StackName'
STAGING='$Staging'
# Docker build DNS: use public resolvers so pip can reach PyPI
mkdir -p /etc/docker
if [ ! -f /etc/docker/daemon.json ]; then
  printf '%s\n' '{"dns":["8.8.8.8","1.1.1.1"]}' > /etc/docker/daemon.json
  systemctl restart docker || service docker restart || true
  sleep 2
elif ! grep -q '"dns"' /etc/docker/daemon.json 2>/dev/null; then
  python3 - <<'PY'
import json
from pathlib import Path
p = Path("/etc/docker/daemon.json")
data = json.loads(p.read_text() or "{}")
data["dns"] = ["8.8.8.8", "1.1.1.1"]
p.write_text(json.dumps(data, indent=2) + "\n")
print("updated docker dns")
PY
  systemctl restart docker || service docker restart || true
  sleep 2
fi
if [ -f "`$STACK/.env" ]; then cp "`$STACK/.env" /tmp/cloudps.env.bak; fi
# Prefer existing CloudPS .env; else migrate from legacy paths
if [ ! -f "`$STACK/.env" ] && [ -f /opt/chiaki-ps5/.env ]; then cp /opt/chiaki-ps5/.env "`$STACK/.env"; fi
if [ ! -f "`$STACK/.env" ] && [ -f /opt/chiaki-session-server/.env ]; then cp /opt/chiaki-session-server/.env "`$STACK/.env"; fi
rsync -a --delete --exclude '.env' --exclude 'client-files/cloudps-share.zip' --exclude 'client-files/chiaki-ng-share.zip' "`$STAGING/chiaki-stack/" "`$STACK/"
mkdir -p "`$STACK/session-server"
rsync -a --delete --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.venv' --exclude 'wheels' "`$STAGING/session-server/" "`$STACK/session-server/"
mkdir -p "`$STACK/auto_capture"
if [ -d "`$STAGING/auto_capture" ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '.venv' --exclude 'wheels' "`$STAGING/auto_capture/" "`$STACK/auto_capture/"
fi
if [ -f /tmp/cloudps.env.bak ]; then mv /tmp/cloudps.env.bak "`$STACK/.env"; fi
if [ ! -f "`$STACK/.env" ] && [ -f "`$STACK/.env.example" ]; then cp "`$STACK/.env.example" "`$STACK/.env"; fi
mkdir -p "`$STACK/client-files"
echo "cleaning old CloudPS/chiaki residue (containers/images; keep .env + session-data)..."
for legacy in /opt/chiaki-session-server /opt/chiaki-ps5; do
  if [ -d "`$legacy" ] && [ "`$legacy" != "`$STACK" ]; then
    (cd "`$legacy" && docker compose down --remove-orphans 2>/dev/null || true)
  fi
done
docker compose -p cloudps down --remove-orphans 2>/dev/null || true
docker compose -p chiaki-ps5 down --remove-orphans 2>/dev/null || true
docker compose -p "`$NAME" down --remove-orphans 2>/dev/null || true
for c in cloudps-session-server cloudps-client-dist cloudps-ps5-capture chiaki-session-server chiaki-client-dist chiaki-ps5-capture; do docker rm -f "`$c" 2>/dev/null || true; done
if docker volume inspect chiaki-ps5_session-data >/dev/null 2>&1; then
  if ! docker volume inspect cloudps-session-data >/dev/null 2>&1; then
    docker volume create cloudps-session-data >/dev/null
    docker run --rm -v chiaki-ps5_session-data:/from -v cloudps-session-data:/to alpine:3.20 sh -c 'cp -a /from/. /to/'
    echo "migrated volume chiaki-ps5_session-data -> cloudps-session-data"
  fi
fi
docker image rm -f cloudps-session-server:latest cloudps-ps5-capture:latest chiaki-session-server:latest chiaki-ps5-capture:latest 2>/dev/null || true
docker image prune -f >/dev/null 2>&1 || true
cd "`$STACK"
docker compose -p "`$NAME" build --no-cache --pull session-server ps5-capture
docker compose -p "`$NAME" up -d --force-recreate --remove-orphans
docker compose -p "`$NAME" ps
rm -rf "`$STAGING"
"@

if ($DryRun) {
    Write-Host "[dry-run] fresh build + force-recreate for $StackName"
} else {
    Invoke-Remote $remote
    Start-Sleep -Seconds 4
    $healthBases = @("http://${HostName}:18080", $PublicBase)
    $okHealth = $false
    foreach ($base in $healthBases) {
        try {
            $h = Invoke-RestMethod "$base/health" -TimeoutSec 20
            Write-Host ("session-server ($base): " + ($h | ConvertTo-Json -Compress))
            $okHealth = $true
            break
        } catch { Write-Warning $_ }
    }
    if (-not $okHealth) { Write-Warning "session-server health not reachable locally or via $PublicBase" }
    try {
        $null = Invoke-WebRequest "http://${HostName}:18081/" -UseBasicParsing -TimeoutSec 15
        Write-Host "client-dist: http://${HostName}:18081/"
    } catch {
        try {
            $null = Invoke-WebRequest "$PublicBase/download/" -UseBasicParsing -TimeoutSec 15
            Write-Host "client-dist: $PublicBase/download/"
        } catch { Write-Warning $_ }
    }
    try {
        $c = Invoke-RestMethod "http://${HostName}:18082/health" -TimeoutSec 15
        Write-Host ("ps5-capture: " + ($c | ConvertTo-Json -Compress))
    } catch {
        try {
            $c = Invoke-RestMethod "$PublicBase/capture/health" -TimeoutSec 15
            Write-Host ("ps5-capture (public): " + ($c | ConvertTo-Json -Compress))
        } catch { Write-Warning $_ }
    }
}

Write-Host "Portainer stack: $StackName"
Write-Host "Admin UI:        http://${HostName}:18080/  (public $PublicBase/)"
Write-Host "Client download: http://${HostName}:18081/  (public $PublicBase/download/)"
Write-Host "PS5 capture:     http://${HostName}:18082/health  (public $PublicBase/capture/health)"

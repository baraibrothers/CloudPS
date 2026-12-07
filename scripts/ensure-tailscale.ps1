<#
.SYNOPSIS
  Ensure Tailscale is installed and the Windows service is running.
  Used by Chiaki-PS5.bat before launching the managed client.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

function Test-TailscaleCli {
    $candidates = @(
        (Get-Command tailscale -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        "$env:ProgramFiles\Tailscale\tailscale.exe",
        "${env:ProgramFiles(x86)}\Tailscale\tailscale.exe",
        "$env:LOCALAPPDATA\Tailscale\tailscale.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }
    return $candidates | Select-Object -First 1
}

function Start-TailscaleService {
    try {
        $svc = Get-Service -Name "Tailscale" -ErrorAction SilentlyContinue
        if ($svc -and $svc.Status -ne "Running") {
            Start-Service -Name "Tailscale" -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 2
        }
    } catch { }
}

$cli = Test-TailscaleCli
if ($cli) {
    Write-Host "Tailscale found: $cli"
    Start-TailscaleService
    exit 0
}

Write-Host "Tailscale not found. Installing (approve UAC if prompted)..."

function Invoke-Elevated([string]$FilePath, [string[]]$ArgumentList) {
    $p = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -Verb RunAs -Wait -PassThru
    return $p.ExitCode
}

$installed = $false
$winget = Get-Command winget -ErrorAction SilentlyContinue
if ($winget) {
    Write-Host "Trying winget install Tailscale.Tailscale..."
    try {
        $code = Invoke-Elevated $winget.Source @(
            "install", "-e", "--id", "Tailscale.Tailscale",
            "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"
        )
        if ($code -eq 0 -or $code -eq -1978335189) { $installed = $true }
    } catch {
        Write-Warning "winget elevate/install failed: $_"
    }
}

if (-not $installed) {
    $msi = Join-Path $env:TEMP ("tailscale-setup-" + [guid]::NewGuid().ToString("n") + ".msi")
    $url = "https://pkgs.tailscale.com/stable/tailscale-setup-latest-amd64.msi"
    Write-Host "Downloading $url"
    try {
        curl.exe -L --fail --retry 3 -o $msi $url
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $msi) -or ((Get-Item $msi).Length -lt 1MB)) {
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $msi
        }
        Write-Host "Running MSI installer..."
        $code = Invoke-Elevated "msiexec.exe" @("/i", $msi, "/qn", "/norestart", "ALLUSERS=1")
        if ($code -eq 0) { $installed = $true }
        else { Write-Warning "msiexec exit $code" }
    } catch {
        Write-Warning "MSI install failed: $_"
    } finally {
        Remove-Item $msi -Force -ErrorAction SilentlyContinue
    }
}

# Wait for CLI to appear
for ($i = 0; $i -lt 90; $i++) {
    $cli = Test-TailscaleCli
    if ($cli) {
        Write-Host "Tailscale ready: $cli"
        Start-TailscaleService
        exit 0
    }
    Start-Sleep -Seconds 1
}

Write-Host "ERROR: Tailscale install did not complete. Install from https://tailscale.com/download and retry."
exit 1

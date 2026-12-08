<#
.SYNOPSIS
  Deploy session-server to Chromebox via the chiaki-ps5 stack (compat wrapper).

.DESCRIPTION
  The old path (/opt/chiaki-session-server) conflicts with the live Portainer stack
  chiaki-ps5, which already owns container name chiaki-session-server.

  This script now forwards to push-chiaki-stack.ps1 so session-server, client-dist,
  and ps5-capture stay in one stack under /opt/chiaki-ps5.
#>
[CmdletBinding()]
param(
    [string]$HostName = "192.168.1.7",
    [string]$User = "root",
    [string]$RemoteDir = "/opt/chiaki-ps5",
    [switch]$SkipBuild,
    [switch]$DryRun,
    [switch]$BuildClient
)

$ErrorActionPreference = "Stop"
$Push = Join-Path $PSScriptRoot "push-chiaki-stack.ps1"

Write-Host "NOTE: deploy-session-server now uses the chiaki-ps5 stack (avoids container name conflict)."
Write-Host "Forwarding to push-chiaki-stack.ps1 → ${User}@${HostName}:${RemoteDir}"

if ($SkipBuild) {
    Write-Warning "SkipBuild is ignored for the unified stack push (compose always rebuilds changed services)."
}

$pushArgs = @{
    HostName  = $HostName
    User      = $User
    RemoteDir = $RemoteDir
    StackName = "chiaki-ps5"
}
if ($DryRun) { $pushArgs.DryRun = $true }
if ($BuildClient) { $pushArgs.BuildClient = $true }

& $Push @pushArgs
exit $LASTEXITCODE

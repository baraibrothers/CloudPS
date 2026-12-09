<#
.SYNOPSIS
  Deploy session-server to Chromebox via the cloudps stack (compat wrapper).

.DESCRIPTION
  Forwards to push-chiaki-stack.ps1 so session-server, client-dist, and
  ps5-capture stay in one Portainer stack under /opt/cloudps.
#>
[CmdletBinding()]
param(
    [string]$HostName = "192.168.1.7",
    [string]$User = "root",
    [string]$RemoteDir = "/opt/cloudps",
    [string]$StackName = "cloudps",
    [switch]$SkipBuild,
    [switch]$DryRun,
    [switch]$BuildClient
)

$ErrorActionPreference = "Stop"
$Push = Join-Path $PSScriptRoot "push-chiaki-stack.ps1"

Write-Host "NOTE: deploy-session-server forwards to push-chiaki-stack (stack $StackName)."
Write-Host "Forwarding to push-chiaki-stack.ps1 → ${User}@${HostName}:${RemoteDir}"

if ($SkipBuild) {
    Write-Warning "SkipBuild is ignored for the unified stack push (compose always rebuilds changed services)."
}

$pushArgs = @{
    HostName  = $HostName
    User      = $User
    RemoteDir = $RemoteDir
    StackName = $StackName
}
if ($DryRun) { $pushArgs.DryRun = $true }
if ($BuildClient) { $pushArgs.BuildClient = $true }

& $Push @pushArgs
exit $LASTEXITCODE

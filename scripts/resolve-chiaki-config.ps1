<#
.SYNOPSIS
  Fetch Chiaki runtime config from the shared Knightflix Button.json (GitHub raw).

.DESCRIPTION
  Reads https://raw.githubusercontent.com/baraibrothers/Button-config/.../Button.json
  and resolves chiaki.sessionServerUrl (with optional local cache / fallback).

  Prints only the session server URL on success (for use by Chiaki-PS5.bat).
  Exit 0 on success, non-zero on failure when no fallback is available.

.PARAMETER ConfigUrl
  Override the JSON URL (default: Button-config raw main).

.PARAMETER FallbackUrl
  Used when the network fetch fails and no valid cache exists.

.PARAMETER CachePath
  Where to store the last good JSON (default: next to this script).
#>
[CmdletBinding()]
param(
    # Prefer /main/ over /refs/heads/main/ — the refs/heads raw CDN often lags after edits.
    [string]$ConfigUrl = "https://raw.githubusercontent.com/baraibrothers/Button-config/main/Button.json",
    [string]$FallbackUrl = "https://cloudps5.knightflix.in",
    [string]$CachePath = "",
    [string]$OutFile = "",
    [switch]$Json
)

$ErrorActionPreference = "Stop"

if (-not $CachePath) {
    $CachePath = Join-Path $PSScriptRoot "chiaki-config.cache.json"
}

function Get-ChiakiSessionUrl([object]$doc) {
    if ($null -eq $doc) { return $null }
    # Preferred for CloudPS: top-level cloudps object (ps5cloud.json)
    if ($doc.cloudps -and $doc.cloudps.sessionServerUrl) {
        $u = [string]$doc.cloudps.sessionServerUrl
        if ($u.Trim()) { return $u.Trim().TrimEnd('/') }
    }
    # Legacy / shared Button.json: top-level chiaki object
    if ($doc.chiaki -and $doc.chiaki.sessionServerUrl) {
        $u = [string]$doc.chiaki.sessionServerUrl
        if ($u.Trim()) { return $u.Trim().TrimEnd('/') }
    }
    # Alternate: button id cloudps5 / chiaki with url field
    if ($doc.buttons) {
        foreach ($b in $doc.buttons) {
            if ($b.id -in @("cloudps5", "chiaki", "chiaki-session") -and $b.url) {
                $u = [string]$b.url
                if ($u.Trim()) { return $u.Trim().TrimEnd('/') }
            }
        }
    }
    return $null
}

function Read-JsonFile([string]$path) {
    if (-not (Test-Path $path)) { return $null }
    try {
        return (Get-Content -Raw -Path $path | ConvertFrom-Json)
    } catch {
        return $null
    }
}

$doc = $null
$source = $null

try {
    $resp = Invoke-WebRequest -Uri $ConfigUrl -UseBasicParsing -TimeoutSec 15
    $text = $resp.Content
    $doc = $text | ConvertFrom-Json
    $source = "remote"
    # Refresh cache on successful parse
    try {
        Set-Content -Path $CachePath -Value $text -Encoding UTF8
    } catch { }
} catch {
    # Diagnostics on stderr so `for /f` in .bat only captures the URL on stdout
    [Console]::Error.WriteLine("Config fetch failed: $($_.Exception.Message)")
    $doc = Read-JsonFile $CachePath
    if ($doc) {
        $source = "cache"
        [Console]::Error.WriteLine("Using cached config: $CachePath")
    }
}

$url = Get-ChiakiSessionUrl $doc
if (-not $url) {
    if ($FallbackUrl) {
        $url = $FallbackUrl.Trim().TrimEnd('/')
        $source = "fallback"
        [Console]::Error.WriteLine("Using fallback session URL")
    } else {
        [Console]::Error.WriteLine("No chiaki.sessionServerUrl in config and no fallback.")
        exit 2
    }
}

if ($Json) {
    $payload = [pscustomobject]@{
        sessionServerUrl = $url
        source           = $source
        configUrl        = $ConfigUrl
    } | ConvertTo-Json -Compress
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $payload)
    } else {
        [Console]::Out.WriteLine($payload)
    }
} else {
    # ASCII file avoids UTF-16 BOM from `powershell > file` which breaks `set /p` in .bat
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $url)
    } else {
        [Console]::Out.WriteLine($url)
    }
}

exit 0

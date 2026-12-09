<#
.SYNOPSIS
  Check CloudPS update manifest, download/apply package if newer, then exit ready to launch.

.DESCRIPTION
  Reads ps5cloud.json (GitHub) for update.version / update.packageUrl / update.packageSha256.
  Falls back to https://cloudps5.knightflix.in/download/update-manifest.json when GitHub is down.
  If remote version > local version.txt, downloads the zip, verifies SHA-256, extracts over AppDir
  (best-effort; locked launcher scripts may be skipped), writes new version.txt, and returns 0.
  Always writes sessionServerUrl to -OutSessionFile when provided.

  Designed to run from CloudPS.bat before starting CloudPS.exe. After a successful apply, the
  same .bat continues and launches the updated EXE.

  Large-zip downloads use curl.exe or WebClient — Windows PowerShell Invoke-WebRequest hangs/fails
  on ~200MB packages and left empty cache files, which is why auto-update appeared broken.
#>
[CmdletBinding()]
param(
    [string]$AppDir = "",
    [string]$ConfigUrl = "https://raw.githubusercontent.com/baraibrothers/Button-config/main/ps5cloud.json",
    [string]$ManifestFallbackUrl = "https://cloudps5.knightflix.in/download/update-manifest.json",
    [string]$FallbackSessionUrl = "https://cloudps5.knightflix.in",
    [string]$OutSessionFile = "",
    [switch]$SkipUpdate
)

$ErrorActionPreference = "Stop"

if (-not $AppDir) { $AppDir = $PSScriptRoot }
$AppDir = (Resolve-Path $AppDir).Path
$versionFile = Join-Path $AppDir "version.txt"
$cacheDir = Join-Path $env:LOCALAPPDATA "GameXVault\CloudPS\update-cache"
$cfgCache = Join-Path $cacheDir "ps5cloud.cache.json"
New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null

function Get-LocalVersion {
    if (Test-Path $versionFile) {
        $v = (Get-Content -Path $versionFile -TotalCount 1 -ErrorAction SilentlyContinue)
        if ($v) { return $v.Trim() }
    }
    return "0.0.0"
}

function ConvertTo-VersionObject([string]$s) {
    $clean = ($s -replace '[^0-9.].*', '').Trim('.')
    if (-not $clean) { $clean = "0.0.0" }
    try { return [version]$clean } catch { return [version]"0.0.0" }
}

function Get-SessionUrlFromDoc($doc) {
    if ($null -eq $doc) { return $null }
    foreach ($key in @("cloudps", "chiaki", "update")) {
        $node = $doc.$key
        if ($node -and $node.sessionServerUrl) {
            $u = [string]$node.sessionServerUrl
            if ($u.Trim()) { return $u.Trim().TrimEnd('/') }
        }
    }
    if ($doc.sessionServerUrl) {
        $u = [string]$doc.sessionServerUrl
        if ($u.Trim()) { return $u.Trim().TrimEnd('/') }
    }
    return $null
}

function ConvertTo-JsonBool($value, [bool]$default) {
    if ($null -eq $value) { return $default }
    if ($value -is [bool]) { return $value }
    $s = "$value".Trim().ToLowerInvariant()
    if ($s -match '^(1|true|yes|on)$') { return $true }
    if ($s -match '^(0|false|no|off)$') { return $false }
    return $default
}

function Get-UpdateInfoFromDoc($doc) {
    if ($null -eq $doc) { return $null }
    $u = $doc.update
    if (-not $u) { return $null }
    return [pscustomobject]@{
        enabled          = (ConvertTo-JsonBool $u.enabled $true)
        version          = [string]$u.version
        packageUrl       = [string]$u.packageUrl
        packageSha256    = ([string]$u.packageSha256).ToLowerInvariant().Replace(" ", "")
        packageSizeBytes = if ($u.packageSizeBytes) { [int64]$u.packageSizeBytes } else { [int64]0 }
        mandatory        = (ConvertTo-JsonBool $u.mandatory $false)
        sessionServerUrl = if ($u.sessionServerUrl) { [string]$u.sessionServerUrl } else { $null }
    }
}

function Read-JsonText([string]$text) {
    # Strip UTF-8 BOM — PowerShell Set-Content -Encoding UTF8 writes one on Windows.
    if ($text.Length -gt 0 -and [int][char]$text[0] -eq 0xFEFF) {
        $text = $text.Substring(1)
    }
    if ($text.StartsWith([char]0xFEFF)) { $text = $text.TrimStart([char]0xFEFF) }
    $text = $text -replace '^\xEF\xBB\xBF', ''
    return ($text | ConvertFrom-Json)
}

function Fetch-Json([string]$url) {
    $resp = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 20
    return [pscustomobject]@{ Text = $resp.Content; Doc = (Read-JsonText $resp.Content) }
}

function Save-Download([string]$Url, [string]$OutPath) {
    $dir = Split-Path $OutPath -Parent
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    if (Test-Path $OutPath) {
        try { Remove-Item -LiteralPath $OutPath -Force -ErrorAction Stop }
        catch {
            $OutPath = Join-Path $dir ("cloudps-share-{0}.zip" -f [guid]::NewGuid().ToString("n"))
            [Console]::Error.WriteLine("Cache zip locked — using $OutPath")
        }
    }
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        Write-Host "Downloading via curl.exe ..."
        $prevEA = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & curl.exe -L --fail --retry 3 --retry-delay 2 --connect-timeout 20 --max-time 900 `
            --progress-bar -o $OutPath $Url
        $code = $LASTEXITCODE
        $ErrorActionPreference = $prevEA
        if ($code -ne 0) {
            throw "curl download failed (exit $code)"
        }
        return $OutPath
    }
    Write-Host "Downloading via WebClient (curl.exe not found) ..."
    $wc = New-Object System.Net.WebClient
    try {
        $wc.DownloadFile($Url, $OutPath)
    } finally {
        $wc.Dispose()
    }
    return $OutPath
}

$doc = $null
$source = $null
try {
    $got = Fetch-Json $ConfigUrl
    $doc = $got.Doc
    $source = "ps5cloud"
    try { Set-Content -Path $cfgCache -Value $got.Text -Encoding UTF8 } catch { }
} catch {
    [Console]::Error.WriteLine("ps5cloud fetch failed: $($_.Exception.Message)")
    if (Test-Path $cfgCache) {
        try {
            $doc = Read-JsonText (Get-Content -Raw $cfgCache)
            $source = "cache"
        } catch { }
    }
}

$sessionUrl = Get-SessionUrlFromDoc $doc
$update = Get-UpdateInfoFromDoc $doc

# Mirror manifest on client-dist (no GitHub required)
if ((-not $update -or -not $update.version -or -not $update.packageUrl) -and $ManifestFallbackUrl) {
    try {
        $man = Fetch-Json $ManifestFallbackUrl
        $m = $man.Doc
        if ($m.version -and $m.packageUrl) {
            $update = [pscustomobject]@{
                enabled          = $true
                version          = [string]$m.version
                packageUrl       = [string]$m.packageUrl
                packageSha256    = ([string]$m.packageSha256).ToLowerInvariant().Replace(" ", "")
                packageSizeBytes = if ($m.packageSizeBytes) { [int64]$m.packageSizeBytes } else { [int64]0 }
                mandatory        = $false
                sessionServerUrl = $null
            }
            if (-not $sessionUrl -and $m.sessionServerUrl) {
                $sessionUrl = ([string]$m.sessionServerUrl).Trim().TrimEnd('/')
            }
            $source = "manifest-fallback"
            [Console]::Error.WriteLine("Using download update-manifest.json")
        }
    } catch {
        [Console]::Error.WriteLine("manifest fallback failed: $($_.Exception.Message)")
    }
}

if (-not $sessionUrl) {
    $sessionUrl = $FallbackSessionUrl.Trim().TrimEnd('/')
}

if ($OutSessionFile) {
    [System.IO.File]::WriteAllText($OutSessionFile, $sessionUrl)
}

if ($SkipUpdate -or $env:CLOUDPS_SKIP_UPDATE -eq "1") {
    [Console]::Error.WriteLine("Update check skipped")
    exit 0
}

if (-not $update -or -not $update.enabled -or -not $update.version -or -not $update.packageUrl) {
    [Console]::Error.WriteLine("No update block in config ($source) — launch current build")
    exit 0
}

$localVer = Get-LocalVersion
$remoteVer = $update.version.Trim()
if ((ConvertTo-VersionObject $remoteVer) -le (ConvertTo-VersionObject $localVer)) {
    [Console]::Error.WriteLine("Up to date: local=$localVer remote=$remoteVer")
    exit 0
}

Write-Host "CloudPS update available: $localVer -> $remoteVer (source=$source)"
Write-Host "Package: $($update.packageUrl)"

$zipPath = Join-Path $cacheDir "cloudps-share-$remoteVer.zip"
$stageDir = Join-Path $cacheDir "staging-$remoteVer"

# Drop corrupt leftovers from failed Invoke-WebRequest attempts (0-byte / tiny files).
if (Test-Path $zipPath) {
    $existing = Get-Item $zipPath
    $minOk = if ($update.packageSizeBytes -gt 0) { [math]::Max(1MB, [int64]($update.packageSizeBytes * 0.5)) } else { 10MB }
    if ($existing.Length -lt $minOk) {
        [Console]::Error.WriteLine("Removing incomplete cache zip ($($existing.Length) bytes)")
        Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
    }
}

try {
    $zipPath = Save-Download -Url $update.packageUrl -OutPath $zipPath
} catch {
    [Console]::Error.WriteLine("Download failed: $($_.Exception.Message)")
    Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
    if ($update.mandatory) { exit 3 }
    exit 0
}

$gotBytes = (Get-Item $zipPath).Length
if ($gotBytes -lt 1MB) {
    [Console]::Error.WriteLine("Download too small ($gotBytes bytes) — aborting update")
    Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
    if ($update.mandatory) { exit 3 }
    exit 0
}
if ($update.packageSizeBytes -gt 0 -and [math]::Abs($gotBytes - $update.packageSizeBytes) -gt 1MB) {
    [Console]::Error.WriteLine("Size mismatch (got $gotBytes, expected $($update.packageSizeBytes))")
    Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
    if ($update.mandatory) { exit 3 }
    exit 0
}
Write-Host ("Downloaded {0:N1} MB" -f ($gotBytes / 1MB))

if ($update.packageSha256) {
    $hash = (Get-FileHash -Algorithm SHA256 -Path $zipPath).Hash.ToLowerInvariant()
    if ($hash -ne $update.packageSha256) {
        [Console]::Error.WriteLine("SHA-256 mismatch (got $hash, expected $($update.packageSha256))")
        Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
        if ($update.mandatory) { exit 4 }
        exit 0
    }
    Write-Host "SHA-256 OK"
}

if (Test-Path $stageDir) { Remove-Item -Recurse -Force $stageDir }
New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
Expand-Archive -Path $zipPath -DestinationPath $stageDir -Force

# Zip may contain a single top-level folder or flat files
$payload = $stageDir
$children = @(Get-ChildItem $stageDir)
if ($children.Count -eq 1 -and $children[0].PSIsContainer) {
    $payload = $children[0].FullName
}
if (-not (Test-Path (Join-Path $payload "CloudPS.exe"))) {
    [Console]::Error.WriteLine("Update package missing CloudPS.exe")
    if ($update.mandatory) { exit 5 }
    exit 0
}

Write-Host "Applying update into $AppDir ..."
Get-ChildItem -Path $payload -Force | ForEach-Object {
    $dest = Join-Path $AppDir $_.Name
    try {
        if ($_.PSIsContainer) {
            Copy-Item -Path $_.FullName -Destination $dest -Recurse -Force -ErrorAction Stop
        } else {
            # Skip overwriting the running .bat if locked; EXE/DLL replace fine before launch.
            Copy-Item -Path $_.FullName -Destination $dest -Force -ErrorAction Stop
        }
    } catch {
        [Console]::Error.WriteLine("Skip $($_.Name): $($_.Exception.Message)")
    }
}

Set-Content -Path $versionFile -Value $remoteVer -Encoding ASCII
Write-Host "Updated to $remoteVer — launching CloudPS"
exit 0

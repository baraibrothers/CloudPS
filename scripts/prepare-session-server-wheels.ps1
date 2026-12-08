# Download manylinux cp312 wheels for offline Docker builds on the Chromebox.
# Prepares both session-server/wheels and auto_capture/wheels (Chromebox has no DNS in builds).
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

function Get-Wheels([string]$Req, [string]$Out) {
    New-Item -ItemType Directory -Force -Path $Out | Out-Null
    Write-Host "Downloading wheels for $Req -> $Out"
    python -m pip download -r $Req -d $Out `
        --python-version 312 --platform manylinux2014_x86_64 `
        --implementation cp --abi cp312 --only-binary=:all:
    # Linux-only extras Windows pip may skip even with --platform
    foreach ($pkg in @("uvloop", "greenlet")) {
        python -m pip download $pkg -d $Out `
            --python-version 312 --platform manylinux2014_x86_64 `
            --implementation cp --abi cp312 --only-binary=:all: `
            --quiet 2>$null
    }
    $n = @(Get-ChildItem $Out -Filter *.whl -ErrorAction SilentlyContinue).Count
    Write-Host ("Wheels ready in {0}: {1}" -f $Out, $n)
    if ($n -lt 1) { throw "No wheels downloaded for $Req" }
}

Get-Wheels (Join-Path $Root "session-server\requirements.txt") (Join-Path $Root "session-server\wheels")
Get-Wheels (Join-Path $Root "auto_capture\requirements.txt") (Join-Path $Root "auto_capture\wheels")

# Download manylinux cp312 wheels for offline Docker builds on the Chromebox.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Req = Join-Path $Root "session-server/requirements.txt"
$Out = Join-Path $Root "session-server/wheels"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
python -m pip download -r $Req -d $Out `
  --python-version 312 --platform manylinux2014_x86_64 `
  --implementation cp --abi cp312 --only-binary=:all:
python -m pip download greenlet -d $Out `
  --python-version 312 --platform manylinux2014_x86_64 `
  --implementation cp --abi cp312 --only-binary=:all:
Write-Host ("Wheels ready: {0}" -f (Get-ChildItem $Out -Filter *.whl).Count)

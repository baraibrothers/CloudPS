# Purge junk devices/leases/audit on live Chromebox session-server DB.
# Keeps PS5 console config + Tailscale auth-key settings.
$ErrorActionPreference = "Stop"
if (-not $env:CHROMEBOX_SSH_PASS) {
    Write-Host "Enter Chromebox password once (not stored in git):"
    $secure = Read-Host -AsSecureString "Password"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $env:CHROMEBOX_SSH_PASS = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}
if (-not $env:CHROMEBOX_SSH_PASS) { throw "Password required" }
python (Join-Path $PSScriptRoot "purge-session-junk.py")
$code = $LASTEXITCODE
Remove-Item Env:CHROMEBOX_SSH_PASS -ErrorAction SilentlyContinue
exit $code

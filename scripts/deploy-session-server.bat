@echo off
setlocal
cd /d "%~dp0\.."
echo NOTE: deploy-session-server updates the cloudps stack (same as push-chiaki-stack).
echo Prefer scripts\push-chiaki-stack.bat — this bat is a thin alias.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy-session-server.ps1" %*
set ERR=%ERRORLEVEL%
if %ERR% neq 0 (
  echo.
  echo deploy-session-server failed with exit code %ERR%
  if not defined CHIAKI_NO_PAUSE pause
  exit /b %ERR%
)
if not defined CHIAKI_NO_PAUSE (
  echo.
  pause
)
exit /b 0

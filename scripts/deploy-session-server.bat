@echo off
setlocal
cd /d "%~dp0\.."
echo NOTE: Prefer push-chiaki-stack.bat for the full chiaki-ps5 Portainer stack.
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

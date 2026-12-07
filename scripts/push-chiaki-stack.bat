@echo off
setlocal
cd /d "%~dp0\.."
rem Optional: set CHROMEBOX_SSH_PASS in this shell before running if you use password auth.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0push-chiaki-stack.ps1" %*
set ERR=%ERRORLEVEL%
if %ERR% neq 0 (
  echo.
  echo push-chiaki-stack failed with exit code %ERR%
  if not defined CHIAKI_NO_PAUSE pause
  exit /b %ERR%
)
if not defined CHIAKI_NO_PAUSE (
  echo.
  pause
)
exit /b 0

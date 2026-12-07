@echo off
setlocal
cd /d "%~dp0\.."
net session >nul 2>&1
if %ERRORLEVEL% neq 0 (
  echo Requesting Administrator privileges...
  powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
    "Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%cd%'"
  exit /b 0
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-chiaki-windows-full.ps1" %*
set ERR=%ERRORLEVEL%
if %ERR% neq 0 (
  echo.
  echo Full build failed with exit code %ERR%
  if not defined CHIAKI_NO_PAUSE pause
  exit /b %ERR%
)
if not defined CHIAKI_NO_PAUSE (
  echo.
  pause
)
exit /b 0

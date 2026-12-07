@echo off
setlocal
cd /d "%~dp0"
set CHIAKI_NO_PAUSE=1

echo === 1/2 Package shareable Chiaki Windows app ===
call "%~dp0scripts\build-chiaki-share.bat"
if errorlevel 1 (
  set CHIAKI_NO_PAUSE=
  echo.
  pause
  exit /b 1
)

echo.
echo === 2/2 Push chiaki-ps5 stack to Chromebox ===
rem Uncomment next line if using password auth (do not commit the password):
rem set CHROMEBOX_SSH_PASS=your-password-here
call "%~dp0scripts\push-chiaki-stack.bat" -PrepareWheels
set ERR=%ERRORLEVEL%
set CHIAKI_NO_PAUSE=
echo.
pause
exit /b %ERR%

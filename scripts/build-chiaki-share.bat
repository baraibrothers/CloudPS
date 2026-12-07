@echo off
setlocal EnableExtensions
cd /d "%~dp0\.."

rem Self-elevate for first-time tool installs (VS Build Tools, Vulkan SDK, etc.)
rem Skip elevation when packaging only or when CHIAKI_NO_ELEVATE=1
net session >nul 2>&1
if %ERRORLEVEL% neq 0 (
  echo %*|findstr /I /C:"-PackageOnly" >nul && goto :run
  if /I "%CHIAKI_NO_ELEVATE%"=="1" goto :run
  echo Requesting Administrator privileges for install/build...
  rem Start-Process rejects empty -ArgumentList; only pass args when present.
  if "%~1"=="" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
      "try { $p = Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%cd%' -Wait -PassThru; exit $p.ExitCode } catch { exit 1 }"
  ) else (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
      "try { $p = Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%cd%' -ArgumentList @('%*') -Wait -PassThru; exit $p.ExitCode } catch { exit 1 }"
  )
  exit /b %ERRORLEVEL%
)
:run

echo.
echo Chiaki full install + build + package
echo This can take a long time on first run.
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-chiaki-share.ps1" %*
set ERR=%ERRORLEVEL%
if %ERR% neq 0 (
  echo.
  echo build-chiaki-share failed with exit code %ERR%
  if not defined CHIAKI_NO_PAUSE pause
  exit /b %ERR%
)
echo.
echo SUCCESS: portable app is under dist\chiaki-ng-Win
echo Zip: chiaki-stack\client-files\chiaki-ng-share.zip
if not defined CHIAKI_NO_PAUSE pause
exit /b 0

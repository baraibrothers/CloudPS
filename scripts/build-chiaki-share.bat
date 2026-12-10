@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0\.."

rem ---------------------------------------------------------------------------
rem Self-elevate ONLY when tools likely need Admin install.
rem Rebuilds (cmake already present) stay in THIS console so errors are visible.
rem Force UAC:   set CHIAKI_FORCE_ELEVATE=1
rem Skip UAC:    set CHIAKI_NO_ELEVATE=1
rem Log always:  dist\build-chiaki-share-latest.log
rem ---------------------------------------------------------------------------

set "LOG_DIR=%CD%\dist"
set "LOG_FILE=%LOG_DIR%\build-chiaki-share-latest.log"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1

net session >nul 2>&1
set "IS_ADMIN=%ERRORLEVEL%"

rem Package-only never needs elevation for tool install
echo %*|findstr /I /C:"-PackageOnly" >nul
if %ERRORLEVEL% equ 0 goto :run

if /I "%CHIAKI_NO_ELEVATE%"=="1" goto :run
if /I "%CHIAKI_FORCE_ELEVATE%"=="1" goto :maybe_elevate

rem Tools already installed? Stay unelevated so Cursor/terminal shows the build.
where cmake >nul 2>&1
if %ERRORLEVEL% equ 0 (
  echo cmake found on PATH — building without UAC elevation ^(set CHIAKI_FORCE_ELEVATE=1 to force^).
  goto :run
)

:maybe_elevate
if "%IS_ADMIN%"=="0" goto :run

echo.
echo Requesting Administrator privileges ^(first-time tool install / forced^)...
echo If you Cancel the UAC prompt, this script exits without building.
echo Full log will be written to:
echo   %LOG_FILE%
echo.

rem Elevated child writes the same log; keep a marker for the parent.
set "ELEV_MARKER=%LOG_DIR%\build-chiaki-share-elev.exit"
del /f /q "%ELEV_MARKER%" >nul 2>&1

if "%~1"=="" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
    "try { $p = Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%CD%' -Wait -PassThru; Set-Content -Path '%ELEV_MARKER%' -Value $p.ExitCode -Encoding ASCII; exit $p.ExitCode } catch { Set-Content -Path '%ELEV_MARKER%' -Value 'uac-cancelled' -Encoding ASCII; Write-Host 'UAC cancelled or elevation failed.' -ForegroundColor Red; exit 1 }"
) else (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
    "try { $p = Start-Process -FilePath '%~f0' -Verb RunAs -WorkingDirectory '%CD%' -ArgumentList @('%*') -Wait -PassThru; Set-Content -Path '%ELEV_MARKER%' -Value $p.ExitCode -Encoding ASCII; exit $p.ExitCode } catch { Set-Content -Path '%ELEV_MARKER%' -Value 'uac-cancelled' -Encoding ASCII; Write-Host 'UAC cancelled or elevation failed.' -ForegroundColor Red; exit 1 }"
)
set ERR=%ERRORLEVEL%
if exist "%ELEV_MARKER%" (
  echo.
  echo Elevation finished. Marker:
  type "%ELEV_MARKER%"
)
if exist "%LOG_FILE%" (
  echo.
  echo ----- last 40 lines of %LOG_FILE% -----
  powershell.exe -NoProfile -Command "Get-Content -LiteralPath '%LOG_FILE%' -Tail 40"
  echo ----- end log -----
)
if %ERR% neq 0 (
  echo.
  echo build-chiaki-share failed with exit code %ERR%
  echo Tip: set CHIAKI_NO_ELEVATE=1 and re-run to build in this window without UAC.
  if not defined CHIAKI_NO_PAUSE pause
)
exit /b %ERR%

:run

echo.
echo CloudPS full install + build + package
echo Log: %LOG_FILE%
echo This can take a long time on first run.
echo.

rem Mode: Testing vs Release (can also pass -Testing / -Release to the .ps1)
set "MODE_ARG="
echo %*|findstr /I /C:"-Testing" /C:"-Release" >nul
if %ERRORLEVEL% equ 0 goto :have_mode
if /I "%CLOUDPS_TESTING%"=="1" (
  set "MODE_ARG=-Testing"
  goto :have_mode
)
if /I "%CLOUDPS_RELEASE%"=="1" (
  set "MODE_ARG=-Release"
  goto :have_mode
)

echo Are you doing testing?
echo   Y = Testing  — local build only ^(no Chromebox upload, no release JSON^)
echo   N = Release  — asks Chromebox SSH password + proves login FIRST,
echo                  then version bump + upload + GitHub JSON
echo   ^(Release aborts with no version change if SSH password/login fails^)
echo.
set /p "TEST_ANS=Testing (Y/N)? "
if /I "%TEST_ANS%"=="Y" set "MODE_ARG=-Testing"
if /I "%TEST_ANS%"=="YES" set "MODE_ARG=-Testing"
if /I "%TEST_ANS%"=="N" set "MODE_ARG=-Release"
if /I "%TEST_ANS%"=="NO" set "MODE_ARG=-Release"
if not defined MODE_ARG set "MODE_ARG=-Testing"

:have_mode
echo Mode arg: %MODE_ARG%
echo.

rem -File keeps %%* argument parsing correct; transcript inside the .ps1 writes the log.
set "CHIAKI_SHARE_LOG=%LOG_FILE%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-chiaki-share.ps1" %* %MODE_ARG%
set ERR=%ERRORLEVEL%
if %ERR% neq 0 (
  echo.
  echo build-chiaki-share failed with exit code %ERR%
  echo See log: %LOG_FILE%
  if exist "%LOG_FILE%" (
    echo ----- last 40 lines -----
    powershell.exe -NoProfile -Command "Get-Content -LiteralPath '%LOG_FILE%' -Tail 40 -ErrorAction SilentlyContinue"
  )
  if not defined CHIAKI_NO_PAUSE pause
  exit /b %ERR%
)

echo.
echo ============================================================
echo  SUCCESS - old build/zip removed after new package completed
echo ============================================================
set "NEW_BUILD=%CD%\dist\CloudPS-Win"
set "ZIP_PATH=%CD%\chiaki-stack\client-files\cloudps-share.zip"
set "BUILD_MODE=unknown"
set "BUILD_VER="
if exist "%CD%\dist\last-chiaki-share-locations.txt" (
  for /f "usebackq tokens=1,* delims==" %%A in ("%CD%\dist\last-chiaki-share-locations.txt") do (
    if /I "%%A"=="NEW_BUILD" set "NEW_BUILD=%%B"
    if /I "%%A"=="ZIP" set "ZIP_PATH=%%B"
    if /I "%%A"=="MODE" set "BUILD_MODE=%%B"
    if /I "%%A"=="VERSION" set "BUILD_VER=%%B"
  )
)
echo.
echo  MODE:
echo    %BUILD_MODE%
if defined BUILD_VER (
  echo  VERSION:
  echo    %BUILD_VER%
)
echo.
echo  NEW BUILD LOCATION:
echo    %NEW_BUILD%
echo.
echo  ZIP LOCATION:
echo    %ZIP_PATH%
echo.
echo  LOG:
echo    %LOG_FILE%
if /I "%BUILD_MODE%"=="release" (
  echo.
  echo  Release JSON to copy was printed above / in the log.
  echo  Also saved: %CD%\dist\ps5cloud.release.json
)
if /I "%BUILD_MODE%"=="testing" (
  echo.
  echo  Testing: no Chromebox upload and no ps5cloud.json publish.
)
echo.
echo ============================================================
if not defined CHIAKI_NO_PAUSE pause
exit /b 0

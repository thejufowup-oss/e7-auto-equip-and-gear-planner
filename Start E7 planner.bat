@echo off
rem Starts the E7 Gear Planner and opens it in its own window.
rem   0. checks for Python 3 and installs numpy + Pillow from app\deps the first time
rem   1. the bridge (its own window, as administrator, because the game runs as admin)
rem   2. the planner helper in this window
rem   3. opens the planner in its own window (Microsoft Edge's app mode, which is part of Windows)
rem   4. installs an update you chose in the planner: the helper stops with code 75, this file copies
rem      the checked release in (app\updater.py) and starts again. If the new helper doesn't start,
rem      the previous version is put back.
rem Paths go to PowerShell through environment variables and stay out of ( ) blocks,
rem so folders such as "E7-Gear-Planner(1)" or names with ' or & still work.
title E7 Gear Planner helper
set "E7_ROOT=%~dp0"
set "APP=%~dp0app"
set "E7_BRIDGE=%~dp0app\bridge\Start bridge.bat"
set "FROMLINK="
if /i "%~1"=="--from-link" set "FROMLINK=1"
rem A restart asked for by the bridge: the planner window is already open, so no new one.
if not exist "%~dp0app\bridge\restart.flag" goto noflag
del "%~dp0app\bridge\restart.flag" >nul 2>nul
set "FROMLINK=1"
:noflag
cd /d "%APP%"

rem Files from a downloaded zip are marked as coming from the internet, and Windows then asks
rem "Are you sure you want to run this?" for every script. Clear that mark for this folder only.
powershell -NoProfile -Command "Get-ChildItem -LiteralPath $env:E7_ROOT -Recurse -File | Unblock-File" >nul 2>nul

rem ---- Python ----
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)" >nul 2>nul && set "PY=python"
if not defined PY goto nopython

rem ---- numpy and Pillow (used to read the game screens) ----
%PY% -c "import numpy, PIL" >nul 2>nul
if not errorlevel 1 goto depsok
echo Installing numpy and Pillow. This happens once.
%PY% -m pip --version >nul 2>nul
if errorlevel 1 %PY% -m ensurepip --user >nul 2>nul
%PY% -m pip install --disable-pip-version-check --no-index --find-links "%APP%\deps" numpy pillow
%PY% -c "import numpy, PIL" >nul 2>nul
if not errorlevel 1 goto depsok
echo The bundled copies don't fit this Python version. Downloading them instead...
%PY% -m pip install --disable-pip-version-check numpy pillow
%PY% -c "import numpy, PIL" >nul 2>nul
if not errorlevel 1 goto depsok
echo.
echo Could not install numpy and Pillow. The planner still works, but scanning the game will not.
echo Try running this in a terminal:  %PY% -m pip install numpy pillow
echo.
:depsok

rem An update downloaded earlier and not installed yet goes in now, before anything starts.
set "NEXT="
if defined FROMLINK set "NEXT=--from-link"
%PY% "%APP%\updater.py" --has-staged >nul 2>nul && goto applyupdate
%PY% "%APP%\updater.py" --finish "%E7_ROOT%." >nul 2>nul

rem Let the planner's "Start the helper" button run this file (e7planner: links, for this Windows user only).
reg add "HKCU\Software\Classes\e7planner" /ve /d "URL:E7 Gear Planner" /f >nul
reg add "HKCU\Software\Classes\e7planner" /v "URL Protocol" /d "" /f >nul
reg add "HKCU\Software\Classes\e7planner\shell\open\command" /ve /d "\"%~f0\" --from-link" /f >nul

rem Is a bridge running? Its heartbeat file changes every second while it runs.
powershell -NoProfile -Command "$f = Join-Path $env:APP 'bridge\status.json'; if ((Test-Path -LiteralPath $f) -and ((Get-Date) - (Get-Item -LiteralPath $f).LastWriteTime).TotalSeconds -lt 6) { exit 0 } else { exit 1 }"
if not errorlevel 1 goto bridgeup
echo Starting the bridge. Choose Yes on the Windows prompt.
powershell -NoProfile -Command "Start-Process -FilePath $env:E7_BRIDGE -Verb RunAs"
goto bridgedone
:bridgeup
echo The bridge is already running.
:bridgedone

rem If the helper is already running, open another planner window (not when the planner's own
rem "Start the helper" button ran this file: it is already open) and stop here.
powershell -NoProfile -Command "try { $null = Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 http://127.0.0.1:8765/status; exit 0 } catch { exit 1 }"
if errorlevel 1 goto runhelper
echo The planner helper is already running.
if not defined FROMLINK %PY% "%APP%\planner_helper.py" --open-window
timeout /t 3 >nul
exit /b

:runhelper
rem The helper serves the planner and opens its window once it is listening.
set "E7_LAUNCHER=1"
if defined FROMLINK %PY% "%APP%\planner_helper.py" --no-open
if not defined FROMLINK %PY% "%APP%\planner_helper.py" --window
set "HCODE=%errorlevel%"
rem 75: you chose Update in the planner, and the release is downloaded and checked.
set "NEXT=--from-link"
if "%HCODE%"=="75" goto applyupdate
rem The helper stopped with an error straight after an update: put the previous version back and start that.
if not "%HCODE%"=="0" %PY% "%APP%\updater.py" --rollback-if-unconfirmed "%E7_ROOT%." && start "E7 Gear Planner helper" "%E7_ROOT%Start E7 planner.bat" --from-link && exit
echo.
pause
exit /b

:applyupdate
rem All on one line on purpose: the update can replace this file, and Windows reads a batch file
rem line by line while it runs. The new copy of this file then starts in a fresh window.
%PY% "%APP%\updater.py" --apply "%E7_ROOT%." & timeout /t 2 >nul & start "E7 Gear Planner helper" "%E7_ROOT%Start E7 planner.bat" %NEXT% & exit

:nopython
echo Python 3 is not installed. The planner opens anyway for planning; scanning and equipping need Python.
start "" "%APP%\E7 Gear Planner.html"
where winget >nul 2>nul
if errorlevel 1 goto manualpy
choice /c YN /m "Install Python 3.13 now with winget"
if errorlevel 2 goto manualpy
winget install -e --id Python.Python.3.13 --scope user --accept-package-agreements --accept-source-agreements
echo.
echo Python is installed. Close this window and double-click "Start E7 planner.bat" again.
pause
exit /b
:manualpy
echo Install Python 3 from python.org and tick "Add python.exe to PATH", then run this file again.
start "" https://www.python.org/downloads/windows/
pause
exit /b

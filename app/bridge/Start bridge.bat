@echo off
rem Runs the E7 bridge as administrator and restarts it if it stops.
rem Paths go to PowerShell through environment variables and stay out of ( ) blocks,
rem so folders such as "E7-Gear-Planner(1)" or names with ' or & still work.
set "E7_SELF=%~f0"
set "E7_HERE=%~dp0"
net session >nul 2>&1
if not errorlevel 1 goto admin
rem Not elevated yet: clear the "downloaded from the internet" mark, then ask for admin once.
powershell -NoProfile -Command "Get-ChildItem -LiteralPath $env:E7_HERE -Recurse -File | Unblock-File" >nul 2>nul
powershell -NoProfile -Command "Start-Process -FilePath $env:E7_SELF -Verb RunAs"
if errorlevel 1 goto declined
exit /b
:declined
echo The bridge needs administrator rights, because the game runs as administrator.
echo Run this file again and choose Yes on the Windows prompt.
pause
exit /b

:admin
title E7 bridge
cd /d "%E7_HERE%"
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY goto nopython

:loop
%PY% "%E7_HERE%e7_bridge.py"
set "CODE=%errorlevel%"
rem 3 = reload with the newest file, 2 = another bridge is already running
if "%CODE%"=="3" goto loop
if "%CODE%"=="2" goto already
echo.
echo The bridge stopped (code %CODE%). Restarting in 5 seconds. Close this window to stop it for good.
timeout /t 5 /nobreak >nul
goto loop

:already
echo.
echo This window will close. The bridge that is already running keeps working.
timeout /t 10
exit /b

:nopython
echo Python 3 is not installed. Run "Start E7 planner.bat" (in the main folder) first.
pause
exit /b

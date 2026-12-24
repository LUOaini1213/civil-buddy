@echo off
setlocal
cd /d "%~dp0"
title Civil Buddy trial
if not exist "runtime\python.exe" goto unzip
"runtime\python.exe" -X utf8 -B "app\trial\start_trial.py" %*
if errorlevel 1 pause
exit /b %errorlevel%

:unzip
echo.
echo   Please unzip the whole folder first, then open this file again.
echo   Right-click the zip file, choose "Extract All".
echo.
pause
exit /b 1

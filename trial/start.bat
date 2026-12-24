@echo off
setlocal
title Civil Buddy trial
rem Windows cannot open files whose whole path is too long. The longest file in this pack needs the rest.
set "here=%~dp0"
if not "%here:~130,1%"=="" goto toolong
cd /d "%~dp0"
if not exist "runtime\python.exe" goto unzip
"runtime\python.exe" -X utf8 -B "app\trial\start_trial.py" %*
set "code=%errorlevel%"
if not "%code%"=="0" pause
exit /b %code%

:toolong
echo.
echo   The path of this folder is too long for Windows, so the program cannot start here.
echo   Move the whole folder to a short place, for example C:\CivilBuddy, and start it there.
echo   More help: READ_ME_FIRST.txt in this folder.
echo.
pause
exit /b 1

:unzip
echo.
echo   Please unzip the whole folder first, then open this file again.
echo   Right-click the zip file, choose "Extract All".
echo   More help: READ_ME_FIRST.txt.
echo.
pause
exit /b 1

@echo off
setlocal DisableDelayedExpansion
if "%~1"=="" (
    echo Drop one local video onto LocalDub.cmd, or run LocalDub.cmd "C:\Videos\sample.mp4"
    if not defined LOCALDUB_BATCH pause
    exit /b 2
)
if not "%~2"=="" (
    echo Please select just one input video for this launcher.
    if not defined LOCALDUB_BATCH pause
    exit /b 2
)
wsl.exe -d Ubuntu-24.04 --cd /home/violet/projects/localdub --exec ./dub "%~f1"
set "result=%errorlevel%"
if not "%result%"=="0" echo LocalDub stopped. See the message above.
if not defined LOCALDUB_BATCH pause
exit /b %result%

@echo off
setlocal DisableDelayedExpansion
if "%~1"=="" (
    echo Drag one local video here, or run LocalDub.cmd "C:\Videos\sample.mp4" [--existing]
    if not defined LOCALDUB_BATCH pause
    exit /b 2
)
set "dub_options="
if /i "%~2"=="--existing" set "dub_options=--subtitles existing --keep-original"
if not "%~2"=="" if not defined dub_options goto usage
if not "%~3"=="" goto usage
if not defined LOCALDUB_WSL_DIR set "LOCALDUB_WSL_DIR=~/projects/localdub"
if defined LOCALDUB_DISTRO (
    wsl.exe --distribution "%LOCALDUB_DISTRO%" --cd "%LOCALDUB_WSL_DIR%" --exec ./dub "%~f1" %dub_options%
) else (
    wsl.exe --cd "%LOCALDUB_WSL_DIR%" --exec ./dub "%~f1" %dub_options%
)
set "result=%errorlevel%"
if not "%result%"=="0" echo LocalDub stopped. See the message above.
if not defined LOCALDUB_BATCH pause
exit /b %result%
:usage
echo Please select one video or one local track folder. Optional argument: --existing
if not defined LOCALDUB_BATCH pause
exit /b 2

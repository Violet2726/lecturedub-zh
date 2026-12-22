@echo off
setlocal DisableDelayedExpansion
if "%~1"=="" (
    echo Drag one local video here, or run LectureDub-ZH.cmd "C:\Videos\sample.mp4" [--existing]
    if not defined LECTUREDUB_ZH_BATCH pause
    exit /b 2
)
set "dub_options="
if /i "%~2"=="--existing" set "dub_options=--subtitles existing --keep-original"
if not "%~2"=="" if not defined dub_options goto usage
if not "%~3"=="" goto usage
if not defined LECTUREDUB_ZH_WSL_DIR set "LECTUREDUB_ZH_WSL_DIR=~/projects/lecturedub-zh"
if defined LECTUREDUB_ZH_DISTRO (
    wsl.exe --distribution "%LECTUREDUB_ZH_DISTRO%" --cd "%LECTUREDUB_ZH_WSL_DIR%" --exec ./dub "%~f1" %dub_options%
) else (
    wsl.exe --cd "%LECTUREDUB_ZH_WSL_DIR%" --exec ./dub "%~f1" %dub_options%
)
set "result=%errorlevel%"
if not "%result%"=="0" echo LectureDub-ZH stopped. See the message above.
if not defined LECTUREDUB_ZH_BATCH pause
exit /b %result%
:usage
echo Please select one video or one local track folder. Optional argument: --existing
if not defined LECTUREDUB_ZH_BATCH pause
exit /b 2

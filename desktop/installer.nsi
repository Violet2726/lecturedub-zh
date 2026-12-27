Unicode True
RequestExecutionLevel user
SetCompressor zlib
!include MUI2.nsh
!include LogicLib.nsh
!include x64.nsh

Name "LectureDub ZH"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\LectureDub-ZH"
Icon "LectureDub\LectureDub.ico"
UninstallIcon "LectureDub\LectureDub.ico"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "LectureDub ZH"
VIAddVersionKey "FileDescription" "LectureDub 中文配音工作站"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "LectureDub-ZH contributors"
BrandingText "LectureDub ZH   ${VERSION}"
ShowInstDetails nevershow
!define APPKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LectureDub-ZH"
!define MUI_ICON "LectureDub\LectureDub.ico"
!define MUI_UNICON "LectureDub\LectureDub.ico"
!define MUI_WELCOMEPAGE_TITLE "安装 LectureDub ZH"
!define MUI_WELCOMEPAGE_TEXT "在此电脑上翻译视频、生成中文配音、校对双语字幕。$\r$\n$\r$\n工作站将安装到当前用户目录。首次使用时请在应用中导入离线资源包，或主动选择联网准备。安装过程不会上传媒体。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\LectureDub.exe"
!define MUI_FINISHPAGE_RUN_TEXT "启动 LectureDub ZH"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

!macro CheckRunning
    System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\LectureDubZH.Studio") p.r0'
    ${If} $0 P<> 0
        System::Call 'kernel32::CloseHandle(p r0)'
        MessageBox MB_OK|MB_ICONEXCLAMATION "请先退出 LectureDub ZH，再继续操作。" /SD IDOK
        Abort
    ${EndIf}
!macroend

Function .onInit
    ${IfNot} ${RunningX64}
        MessageBox MB_OK|MB_ICONSTOP "需要 64 位 Windows。" /SD IDOK
        Abort
    ${EndIf}
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\LectureDub-ZH"
    !insertmacro CheckRunning
    IfFileExists "$INSTDIR\*.*" 0 ready
    IfFileExists "$INSTDIR\Uninstall.exe" ready 0
    MessageBox MB_OK|MB_ICONSTOP "目标目录已有其他文件，已停止安装。" /SD IDOK
    Abort
    ready:
FunctionEnd

Function un.onInit
    !insertmacro CheckRunning
    StrCmp $INSTDIR "$LOCALAPPDATA\Programs\LectureDub-ZH" valid
    Abort
    valid:
FunctionEnd

Section "LectureDub ZH"
    SetShellVarContext current
    SetOutPath "$INSTDIR"
    SetOverwrite on
    File /r "${SOURCE}\*.*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateShortcut "$SMPROGRAMS\LectureDub ZH.lnk" "$INSTDIR\LectureDub.exe"
    WriteRegStr HKCU "${APPKEY}" "DisplayName" "LectureDub ZH"
    WriteRegStr HKCU "${APPKEY}" "DisplayIcon" "$INSTDIR\LectureDub.exe"
    WriteRegStr HKCU "${APPKEY}" "Publisher" "LectureDub-ZH"
    WriteRegStr HKCU "${APPKEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${APPKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${APPKEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
    WriteRegDWORD HKCU "${APPKEY}" "NoModify" 1
    WriteRegDWORD HKCU "${APPKEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    Delete "$SMPROGRAMS\LectureDub ZH.lnk"
    !include "${REMOVE_LIST}"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
    DeleteRegKey HKCU "${APPKEY}"
SectionEnd

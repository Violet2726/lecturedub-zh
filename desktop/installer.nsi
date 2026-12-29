Unicode True
RequestExecutionLevel user
SetCompressor zlib
AllowSkipFiles off
Var Tree
Var RemoveFailed
Var Stage
Var Previous
Var Pending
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
!define MUI_WELCOMEPAGE_TEXT "在此电脑上翻译视频、生成中文配音、校对双语字幕。$\r$\n$\r$\n工作站将安装到当前用户目录。升级将保留已有的模型、任务与草稿。首次使用时请在应用内导入离线资源包，或主动选择联网准备。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\LectureDub.exe"
!define MUI_FINISHPAGE_RUN_TEXT "启动 LectureDub ZH"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; Reuse the editor's single-instance gate while changing its files.
!macro LockStudio
    System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\LectureDubZH.Studio") p.r8 ?e'
    Pop $0
    ${If} $8 P= 0
    ${OrIf} $0 = 183
        MessageBox MB_OK|MB_ICONEXCLAMATION "应用或安装程序正在运行，请关闭后重试。" /SD IDOK
        Abort
    ${EndIf}
!macroend

; Directory bit set, reparse bit clear. Invalid attributes also fail this check.
!macro IfPlainDirectory path
    StrCpy $1 "${path}"
    System::Call 'kernel32::GetFileAttributesW(w r1) i.r0'
    IntOp $0 $0 & 0x410
    ${If} $0 = 0x10
!macroend

!macro CheckRunning
    System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\LectureDubZH.Studio") p.r0'
    ${If} $0 P<> 0
        System::Call 'kernel32::CloseHandle(p r0)'
        MessageBox MB_OK|MB_ICONEXCLAMATION "请先退出 LectureDub ZH，再继续操作。" /SD IDOK
        Abort
    ${EndIf}
!macroend

!macro CheckTarget empty owned foreign
    IfFileExists "$INSTDIR\*.*" 0 ${empty}
    !insertmacro IfPlainDirectory "$INSTDIR"
        IfFileExists "$INSTDIR\Uninstall.exe" 0 ${foreign}
        ReadRegStr $2 HKCU "${APPKEY}" "InstallLocation"
        StrCmp $2 "$INSTDIR" ${owned}
        ; An interrupted first install may have switched the tree before
        ; registration. A lone Uninstall.exe never proves ownership.
        StrCmp $2 "" 0 ${foreign}
        ReadRegStr $Pending HKCU "${APPKEY}" "PendingSetup"
        StrCmp $Pending "" ${foreign}
        ClearErrors
        FileOpen $3 "$INSTDIR\.pending-setup" r
        IfErrors ${foreign}
        FileRead $3 $4
        FileClose $3
        IfErrors ${foreign}
        StrCmp $4 $Pending ${owned} ${foreign}
    ${EndIf}
    Goto ${foreign}
!macroend

Function .onInit
    ${IfNot} ${RunningX64}
        MessageBox MB_OK|MB_ICONSTOP "需要 64 位 Windows。" /SD IDOK
        Abort
    ${EndIf}
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\LectureDub-ZH"
    !insertmacro CheckRunning
    !insertmacro CheckTarget ready ready occupied
    occupied:
    MessageBox MB_OK|MB_ICONSTOP "目标目录不属于已登记的安装。请先将该目录另存，再运行安装程序。" /SD IDOK
    Abort
    ready:
FunctionEnd

Function un.onInit
    !insertmacro CheckRunning
    StrCmp $INSTDIR "$LOCALAPPDATA\Programs\LectureDub-ZH" valid
    Abort
    valid:
    ReadRegStr $2 HKCU "${APPKEY}" "InstallLocation"
    StrCmp $2 "$INSTDIR" registered_uninstall
    Abort
    registered_uninstall:
    !insertmacro IfPlainDirectory "$INSTDIR"
        Return
    ${EndIf}
    Abort
FunctionEnd

Function CleanTree
    !include "${REMOVE_LIST}"
FunctionEnd

Section "LectureDub ZH"
    SetShellVarContext current
    !insertmacro LockStudio
    ; Extract on the destination volume. Until the switch the old app stays intact.
    ClearErrors
    SetOutPath "$LOCALAPPDATA\Programs"
    IfErrors failed
    System::Call 'kernel32::GetCurrentProcessId() i.r0'
    StrCpy $Stage "$INSTDIR.setup.$0"
    StrCpy $Previous "$INSTDIR.previous.$0"
    System::Call 'kernel32::CreateDirectoryW(w "$Stage", p 0) i.r0'
    ${If} $0 = 0
        MessageBox MB_OK|MB_ICONSTOP "无法创建临时安装目录。请检查权限和磁盘空间。" /SD IDOK
        Abort
    ${EndIf}
    ClearErrors
    SetOutPath "$Stage"
    IfErrors failed
    SetDateSave on
    File /r "${SOURCE}\*.*"
    WriteUninstaller "$Stage\Uninstall.exe"
    SetOutPath "$LOCALAPPDATA\Programs"
    IfErrors failed
    StrCpy $Pending ""
    !insertmacro CheckTarget fresh owned failed
    owned:
        ClearErrors
        ${If} $Pending != ""
            ; Promote only a matched recovery marker, under the studio lock.
            WriteRegStr HKCU "${APPKEY}" "InstallLocation" "$INSTDIR"
            IfErrors failed
            Delete "$INSTDIR\.pending-setup"
            DeleteRegValue HKCU "${APPKEY}" "PendingSetup"
            StrCpy $Pending ""
            ClearErrors
        ${EndIf}
        Rename "$INSTDIR" "$Previous"
        IfErrors failed
        Rename "$Stage" "$INSTDIR"
        IfErrors rollback
        Goto installed
    fresh:
        StrCpy $Previous ""
        System::Call 'ole32::CoCreateGuid(g .r3) i.r0'
        StrCmp $0 "0" 0 failed
        StrCpy $Pending $3
        StrCmp $Pending "" failed
        ClearErrors
        FileOpen $4 "$Stage\.pending-setup" w
        IfErrors failed
        FileWrite $4 "$Pending"
        FileClose $4
        WriteRegStr HKCU "${APPKEY}" "PendingSetup" "$Pending"
        IfErrors failed
        Rename "$Stage" "$INSTDIR"
        IfErrors failed installed
    rollback:
        Rename "$Previous" "$INSTDIR"
        IfErrors 0 failed
        MessageBox MB_OK|MB_ICONSTOP "未能切换版本。旧程序保留在以下目录，请关闭占用文件的程序后将其改回原名。$\r$\n$Previous" /SD IDOK
        Abort
    failed:
        StrCmp $Stage "" notify_failed
        StrCmp $Previous "" 0 +2
        Delete "$Stage\.pending-setup"
        StrCpy $Tree "$Stage"
        Call CleanTree
    notify_failed:
        MessageBox MB_OK|MB_ICONSTOP "安装未完成。原程序和任务已保留，请检查磁盘空间并关闭占用文件的程序后重试。" /SD IDOK
        Abort
    installed:
    ClearErrors
    SetOutPath "$INSTDIR"
    CreateShortcut "$SMPROGRAMS\LectureDub ZH.lnk" "$INSTDIR\LectureDub.exe"
    WriteRegStr HKCU "${APPKEY}" "DisplayName" "LectureDub ZH"
    WriteRegStr HKCU "${APPKEY}" "DisplayIcon" "$INSTDIR\LectureDub.exe"
    WriteRegStr HKCU "${APPKEY}" "Publisher" "LectureDub-ZH"
    WriteRegStr HKCU "${APPKEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${APPKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${APPKEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
    WriteRegDWORD HKCU "${APPKEY}" "NoModify" 1
    WriteRegDWORD HKCU "${APPKEY}" "NoRepair" 1
    IfErrors 0 registered
    MessageBox MB_OK|MB_ICONEXCLAMATION "程序文件已安装，但未能登记快捷方式或卸载信息。请检查权限并重新运行安装程序。" /SD IDOK
    SetErrorLevel 2
    Goto release
    registered:
    ${If} $Pending != ""
        Delete "$INSTDIR\.pending-setup"
        DeleteRegValue HKCU "${APPKEY}" "PendingSetup"
    ${EndIf}
    ${If} $Previous != ""
        StrCpy $Tree "$Previous"
        Call CleanTree
        IfFileExists "$Previous\*.*" 0 release
        MessageBox MB_OK|MB_ICONINFORMATION "已保留旧目录中的其他文件。$\r$\n$Previous" /SD IDOK
    ${EndIf}
    release:
    System::Call 'kernel32::CloseHandle(p r8)'
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    !insertmacro LockStudio
    SetOutPath "$TEMP"
    StrCpy $Tree "$INSTDIR"
    ClearErrors
    !include "${REMOVE_LIST}"
    StrCmp $RemoveFailed "1" incomplete
    Delete "$SMPROGRAMS\LectureDub ZH.lnk"
    DeleteRegKey HKCU "${APPKEY}"
    IfErrors incomplete
    Goto removed
    incomplete:
        MessageBox MB_OK|MB_ICONEXCLAMATION "卸载未完成。请关闭占用程序文件的应用，检查权限后重试。任务和草稿已保留。" /SD IDOK
        SetErrorLevel 2
    removed:
SectionEnd

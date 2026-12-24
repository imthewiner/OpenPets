; OpenPets NSIS 安装脚本
; 编译： makensis installer\openpets.nsi
; 产物： release\OpenPets-Setup-1.0.0.exe
; 说明：装到用户目录（%LOCALAPPDATA%\Programs\OpenPets），不需要管理员权限

Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"

!define APPNAME "OpenPets"
!define APPVERSION "1.0.4"
!define APPEXE "OpenPets.exe"
!define PUBLISHER "OpenPets Studio"
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\OpenPets"
!define RUNKEY "Software\Microsoft\Windows\CurrentVersion\Run"

Name "${APPNAME} ${APPVERSION}"
OutFile "..\release\OpenPets-Setup-${APPVERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APPNAME}"
InstallDirRegKey HKCU "${UNINSTKEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APPEXE}"
!define MUI_FINISHPAGE_RUN_TEXT "立即启动 OpenPets"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Section "OpenPets 主程序" SEC_MAIN
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "..\dist\OpenPets\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateDirectory "$SMPROGRAMS\OpenPets"
  CreateShortcut "$SMPROGRAMS\OpenPets\OpenPets.lnk" "$INSTDIR\${APPEXE}"
  CreateShortcut "$SMPROGRAMS\OpenPets\卸载 OpenPets.lnk" "$INSTDIR\Uninstall.exe"

  WriteRegStr   HKCU "${UNINSTKEY}" "DisplayName"     "${APPNAME}"
  WriteRegStr   HKCU "${UNINSTKEY}" "DisplayVersion"  "${APPVERSION}"
  WriteRegStr   HKCU "${UNINSTKEY}" "DisplayIcon"     "$INSTDIR\${APPEXE}"
  WriteRegStr   HKCU "${UNINSTKEY}" "Publisher"       "${PUBLISHER}"
  WriteRegStr   HKCU "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr   HKCU "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINSTKEY}" "EstimatedSize" 250000
SectionEnd

Section "桌面快捷方式" SEC_DESKTOP
  CreateShortcut "$DESKTOP\OpenPets.lnk" "$INSTDIR\${APPEXE}"
SectionEnd

Section "开机自动启动" SEC_AUTORUN
  WriteRegStr HKCU "${RUNKEY}" "OpenPets" '"$INSTDIR\${APPEXE}"'
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_MAIN}    "桌宠主体（含 Live2D 模型、语音与控制面）"
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_DESKTOP} "在桌面创建快捷方式"
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_AUTORUN} "登录 Windows 后自动启动桌宠"
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  Delete "$DESKTOP\OpenPets.lnk"
  Delete "$SMPROGRAMS\OpenPets\OpenPets.lnk"
  Delete "$SMPROGRAMS\OpenPets\卸载 OpenPets.lnk"
  RMDir  "$SMPROGRAMS\OpenPets"

  DeleteRegValue HKCU "${RUNKEY}" "OpenPets"
  DeleteRegKey   HKCU "${UNINSTKEY}"

  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\${APPEXE}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  ; 用户数据（%LOCALAPPDATA%\OpenPets：设置、历史、日志）卸载时保留
SectionEnd

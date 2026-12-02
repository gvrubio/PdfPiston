; PdfPiston installer. Build after PyInstaller + bundle_extras.py:  makensis installer.nsi  ->  dist\PdfPiston-Setup.exe
; Silent:  PdfPiston-Setup.exe /S /CurrentUser     or (from an admin prompt)  /S /AllUsers     [/D=C:\some\dir  last]
Unicode True
!ifndef VERSION
  !define VERSION "1.0.1"
!endif
!define APP "PdfPiston"
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP}"

; "Highest": administrators can pick all users or just themselves; standard users get a per-user install without a password prompt
!define MULTIUSER_EXECUTIONLEVEL Highest
!define MULTIUSER_MUI
!define MULTIUSER_INSTALLMODE_COMMANDLINE
!define MULTIUSER_USE_PROGRAMFILES64
!define MULTIUSER_INSTALLMODE_INSTDIR "${APP}"
!define MULTIUSER_INSTALLMODE_DEFAULT_REGISTRY_KEY "${UNKEY}"
!define MULTIUSER_INSTALLMODE_DEFAULT_REGISTRY_VALUENAME "InstallMode"
!define MULTIUSER_INSTALLMODE_INSTDIR_REGISTRY_KEY "${UNKEY}"
!define MULTIUSER_INSTALLMODE_INSTDIR_REGISTRY_VALUENAME "InstallLocation"
!include MultiUser.nsh
!include MUI2.nsh
!include x64.nsh

Name "${APP}"
OutFile "dist\${APP}-Setup.exe"
SetCompressor /SOLID lzma

!define MUI_ICON "piston.ico"
!define MUI_UNICON "piston.ico"
; started through Explorer so it is not elevated: Windows blocks drag and drop into an elevated window
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION Launch
!define MUI_FINISHPAGE_LINK "Enjoying PdfPiston? Buy me a coffee"
!define MUI_FINISHPAGE_LINK_LOCATION "https://ko-fi.com/guillermovidal"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MULTIUSER_PAGE_INSTALLMODE
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "${APP} needs 64-bit Windows." /SD IDOK
    Abort
  ${EndIf}
  SetRegView 64
  !insertmacro MULTIUSER_INIT
FunctionEnd

Function un.onInit
  SetRegView 64
  !insertmacro MULTIUSER_UNINIT
FunctionEnd

Function Launch
  Exec '"$WINDIR\explorer.exe" "$INSTDIR\${APP}.exe"'
FunctionEnd

; only what we installed: never a recursive delete of $INSTDIR, which the user may have pointed at a shared folder
!macro RemoveFiles
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR\licenses"
  Delete "$INSTDIR\${APP}.exe"
  Delete "$INSTDIR\7za.exe"
  Delete "$INSTDIR\README.md"
!macroend

Section "${APP}" SecApp
  SectionIn RO
  ${If} ${FileExists} "$INSTDIR\${APP}.exe"  ; upgrade: drop the old version's files first
    !insertmacro RemoveFiles
  ${EndIf}
  SetOutPath "$INSTDIR"
  File /r "dist\${APP}\*"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateShortcut "$SMPROGRAMS\${APP}.lnk" "$INSTDIR\${APP}.exe"
  WriteRegStr SHCTX "${UNKEY}" "DisplayName" "${APP}"
  WriteRegStr SHCTX "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr SHCTX "${UNKEY}" "Publisher" "${APP}"
  WriteRegStr SHCTX "${UNKEY}" "DisplayIcon" "$INSTDIR\${APP}.exe"
  WriteRegStr SHCTX "${UNKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr SHCTX "${UNKEY}" "InstallMode" "$MultiUser.InstallMode"
  WriteRegStr SHCTX "${UNKEY}" "UninstallString" '"$INSTDIR\uninstall.exe" /$MultiUser.InstallMode'
  WriteRegStr SHCTX "${UNKEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /$MultiUser.InstallMode /S'
  WriteRegDWORD SHCTX "${UNKEY}" "NoModify" 1
  WriteRegDWORD SHCTX "${UNKEY}" "NoRepair" 1
  SectionGetSize ${SecApp} $0
  WriteRegDWORD SHCTX "${UNKEY}" "EstimatedSize" $0
SectionEnd

Section /o "Desktop shortcut"
  CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\${APP}.exe"
SectionEnd

Section "Uninstall"
  !insertmacro RemoveFiles
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\${APP}.lnk"
  Delete "$DESKTOP\${APP}.lnk"
  DeleteRegKey SHCTX "${UNKEY}"
SectionEnd

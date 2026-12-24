; OpenPets 安装包脚本（Inno Setup 6）
; 编译： "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\openpets.iss
; 前置：先跑 pyinstaller openpets.spec，产物在 dist\OpenPets\

#define AppName "OpenPets"
#define AppVersion "1.0.0"
#define AppPublisher "OpenPets Studio"
#define AppExe "OpenPets.exe"

[Setup]
AppId={{7C4A1B2E-9D33-4E7A-9A55-OPENPETS0001}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\release
OutputBaseFilename=OpenPets-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
; 桌宠是透明置顶窗口，不需要管理员权限，装到用户目录即可

[Languages]
Name: "chinese"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："
Name: "autostart"; Description: "开机自启动"; GroupDescription: "启动选项："

[Files]
; 整个 dist\OpenPets 目录（含 _internal、Resources）
Source: "..\dist\OpenPets\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\卸载 {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; 开机自启（与 paiban 一样写在 HKCU，卸载时清掉）
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
  ValueName: "OpenPets"; Flags: uninsdeletevalue; Tasks: autostart; \
  ValueData: """{app}\{#AppExe}"""

[Run]
Filename: "{app}\{#AppExe}"; Description: "立即启动 {#AppName}"; \
  Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清程序目录，用户数据在 %LOCALAPPDATA%\OpenPets，卸载不动
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\version.json"

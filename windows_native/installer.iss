; ForTest-Fast 0.2.21.261225004 纯原生 Windows x64 安装器。
#ifndef MyAppVersion
  #define MyAppVersion "0.2.21.261225004"
#endif
#ifndef MyWindowsVersion
  ; Windows 数字资源每段限 16 位；完整日期迭代使用文本产品版本。
  #define MyWindowsVersion "0.2.21.4"
#endif

#define MyAppName "ForTest-Fast"
#define MyAppExeName "ForTest-Fast.exe"

[Setup]
AppId={{C64A5BAD-49D6-484C-BB06-328104C4C44F}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=ForTest-Fast
AppComments=ForTest-Fast 测试与部署工具纯原生 Windows x64 桌面端
VersionInfoVersion={#MyWindowsVersion}
VersionInfoTextVersion={#MyAppVersion}
VersionInfoCompany=ForTest-Fast
VersionInfoDescription=ForTest-Fast 安装程序
VersionInfoProductName=ForTest-Fast
VersionInfoProductVersion={#MyWindowsVersion}
VersionInfoProductTextVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
UsePreviousAppDir=no
; 隔离验收使用独立安装路径，不注册卸载项或改写已有快捷方式。
Uninstallable=not IsValidationInstall
UsePreviousGroup=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist\installer
OutputBaseFilename=ForTest-Fast-Windows-x64-Setup-{#MyAppVersion}
SetupIconFile=assets\ForTester.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter=ForTest-Fast.exe
RestartApplications=no
MinVersion=10.0.17763

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
Source: "dist\ForTest-Fast\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; 覆盖升级必须先移除旧 PyInstaller 运行时，避免过期二进制和包元数据污染新版本。
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Check: not IsValidationInstall
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Check: not IsValidationInstall

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
var
  DeleteUserDataOnUninstall: Boolean;

function IsValidationInstall(): Boolean;
begin
  Result := ExpandConstant('{param:ForTestValidation|0}') = '1';
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not IsWin64 then
  begin
    MsgBox('ForTest-Fast 仅支持 64 位 Windows。', mbError, MB_OK);
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Folder: String;
begin
  { 自定义目录和 /DIR 参数同样需要验证，禁止清理其他应用的运行时。 }
  Result := '';
  Folder := AddBackslash(ExpandConstant('{app}'));
  if FileExists(Folder + 'ForTest.exe') or FileExists(Folder + 'ForTester.exe') or
     FileExists(Folder + 'QAQ.exe') or FileExists(Folder + 'PRDtoCASE.exe') or
     (DirExists(Folder + '_internal') and not FileExists(Folder + '{#MyAppExeName}')) then
    Result := '此目录已被其他应用使用。请选择独立的 ForTest-Fast 安装目录。';
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  DeleteUserDataOnUninstall := False;
  if not UninstallSilent then
  begin
    DeleteUserDataOnUninstall := MsgBox(
      '是否同时删除 ForTest-Fast 的全部用户数据？' + #13#10 + #13#10 +
      '选择“否”将保留配置、任务记录和生成文件，重新安装后可继续使用。' + #13#10 +
      '选择“是”将永久删除这些数据以及已保存的连接凭据。',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2
    ) = IDYES;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    { 开机启动项不属于用户业务数据，卸载时始终清理，避免残留失效路径。 }
    RegDeleteValue(
      HKCU,
      'Software\Microsoft\Windows\CurrentVersion\Run',
      '{#MyAppName}'
    );
    if DeleteUserDataOnUninstall then
    begin
      if not Exec(
        ExpandConstant('{app}\{#MyAppExeName}'),
        '--delete-user-data',
        '', SW_HIDE, ewWaitUntilTerminated, ResultCode
      ) or (ResultCode <> 0) then
        MsgBox('未能完整清理 Fast 用户数据，请检查目录和凭据。', mbError, MB_OK);
    end;
  end;
end;

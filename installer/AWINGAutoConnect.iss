#define AppName "AWING Auto-Connect"
#define AppExeName "AWINGAutoConnect.exe"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{7D63AF09-5D76-43DC-940B-611D3158428B}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=AWING Auto-Connect
DefaultDirName={localappdata}\Programs\AWINGAutoConnect
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=AWINGAutoConnect-Setup
SetupIconFile=..\app\icon.ico
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; force: the updater starts Setup while the old app is still exiting; without it Setup
; shows "unable to close applications" and waits for a click.
CloseApplications=force
RestartApplications=no
CloseApplicationsFilter={#AppExeName}
DisableWelcomePage=yes
Uninstallable=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng trên Desktop"; GroupDescription: "Lối tắt:"; Flags: unchecked

[Files]
Source: "..\dist\AWINGAutoConnect\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Drop the previous version's libraries so an upgrade never mixes old and new files.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\AWING Auto-Connect"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\AWING Auto-Connect"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Flags: nowait; Check: ShouldRestartApplication

[Code]
function SetEnvironmentVariableW(Name, Value: String): Boolean;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function ShouldRestartApplication: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/AWINGRESTART=1') = 0 then
      Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  { Started by the in-app updater: the old app needs several seconds to exit. Wait for it here,
    with visible text, instead of letting Restart Manager block the wizard (shown as "Not
    responding") until its own timeout. }
  if ShouldRestartApplication then
  begin
    WizardForm.PreparingLabel.Caption := 'Waiting for AWING Auto-Connect to close...';
    WizardForm.PreparingLabel.Visible := True;
    Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -ExecutionPolicy Bypass -Command "Wait-Process -Name AWINGAutoConnect -Timeout 25 -ErrorAction SilentlyContinue"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
end;

function InitializeSetup: Boolean;
begin
  { Setup is started by the running PyInstaller app and inherits its _PYI_* state; without
    this the restarted app looks for the old app's deleted _MEI temp folder and fails to
    load python DLL. }
  SetEnvironmentVariableW('PYINSTALLER_RESET_ENVIRONMENT', '1');
  Result := True;
end;

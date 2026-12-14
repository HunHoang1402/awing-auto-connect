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
CloseApplications=yes
RestartApplications=no
CloseApplicationsFilter={#AppExeName}
DisableWelcomePage=yes
Uninstallable=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng trên Desktop"; GroupDescription: "Lối tắt:"; Flags: unchecked

[Files]
Source: "..\dist\AWINGAutoConnect.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\AWING Auto-Connect"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\AWING Auto-Connect"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Flags: nowait; Check: ShouldRestartApplication

[Code]
function ShouldRestartApplication: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/AWINGRESTART=1') = 0 then
      Result := True;
end;

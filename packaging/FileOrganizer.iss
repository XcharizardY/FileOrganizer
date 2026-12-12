; Inno Setup script for the packaged FileOrganizer build.
; Build the exe first with: powershell -File packaging\build.ps1
; Compile this script with Inno Setup 6 (ISCC.exe).

#define MyAppName "FileOrganizer"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "FileOrganizer"
#define MyAppExeName "FileOrganizer.exe"

[Setup]
; A new AppId makes this a separate product from the pre-rename build.
; Uninstall the old build after verifying this one; that removes its files.
AppId={{FD2AAA98-B236-4ED3-A188-3805D1320FD2}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=FileOrganizer-Setup
SetupIconFile=..\assets\FileOrganizer.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
VersionInfoVersion={#MyAppVersion}.0
; The second mutex is migration-only: it prevents this build and an older
; pre-rename install from running at the same time during an upgrade.
AppMutex=FileOrganizerSingleInstance,FileOrganizerStealthSingleInstance
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
Source: "..\dist\FileOrganizer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RunKey: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    RunKey := 'Software\Microsoft\Windows\CurrentVersion\Run';
    RegDeleteValue(HKEY_CURRENT_USER, RunKey, '{#MyAppName}');
    // Remove the startup value written by builds released before the rename.
    RegDeleteValue(HKEY_CURRENT_USER, RunKey, 'FileOrganizerStealth');
  end;
end;

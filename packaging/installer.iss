; Inno Setup script – build with:  iscc packaging\installer.iss   (after PyInstaller)
#define AppName "Gigarow"
#define AppVersion "1.2.5"
#define Publisher "Gigarow contributors"
#define AppURL "https://github.com/StrelokL94/Gigarow"

[Setup]
AppId={{CA36D49B-3690-443F-908E-AAAD95CCDFE5}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#Publisher}
AppPublisherURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
PrivilegesRequiredOverridesAllowed=dialog
LicenseFile=..\LICENSE
OutputDir=..\Output
OutputBaseFilename={#AppName}-{#AppVersion}-Setup
SetupIconFile=..\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
UninstallDisplayIcon={app}\Gigarow.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked
Name: "openwith"; Description: "Add {#AppName} to the 'Open with' menu for .csv, .tsv and .parquet files"

[Files]
Source: "..\dist\Gigarow\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\Gigarow.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Gigarow.exe"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "Software\Classes\Applications\Gigarow.exe\shell\open\command"; ValueType: string; ValueData: """{app}\Gigarow.exe"" ""%1"""; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.csv\OpenWithList\Gigarow.exe"; ValueType: string; ValueData: ""; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.tsv\OpenWithList\Gigarow.exe"; ValueType: string; ValueData: ""; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.parquet\OpenWithList\Gigarow.exe"; ValueType: string; ValueData: ""; Flags: uninsdeletekey; Tasks: openwith

[Run]
Filename: "{app}\Gigarow.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[Setup]
AppName=FinDash Pro
AppVersion=2.0
DefaultDirName={autopf}\FinDash Pro
DefaultGroupName=FinDash Pro
OutputDir=dist
OutputBaseFilename=FinDash_Installer
Compression=lzma2
SolidCompression=yes
SetupIconFile=favicon.ico
UninstallDisplayIcon={app}\FinDash.exe
ArchitecturesInstallIn64BitMode=x64

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\FinDash.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\FinDash Pro"; Filename: "{app}\FinDash.exe"
Name: "{commondesktop}\FinDash Pro"; Filename: "{app}\FinDash.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FinDash.exe"; Description: "{cm:LaunchProgram,FinDash Pro}"; Flags: nowait postinstall skipifsilent

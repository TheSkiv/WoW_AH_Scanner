; Inno Setup script. Per-user install, no admin rights needed.
; Installing a newer version over an older one updates it in place;
; settings and history (in %LOCALAPPDATA%\WoW_AH_Scanner) are kept.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6B0C2F0E-8E4A-4C7A-9F2B-2D3A9E51A7C4}
AppName=WoW AH Scanner
AppVersion={#AppVersion}
AppPublisher=Gordej
DefaultDirName={localappdata}\Programs\WoW AH Scanner
DefaultGroupName=WoW AH Scanner
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=WoW-AH-Scanner-Setup-{#AppVersion}
SetupIconFile=..\assets\icons\app.ico
UninstallDisplayIcon={app}\WoW AH Scanner.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\WoW AH Scanner\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\WoW AH Scanner"; Filename: "{app}\WoW AH Scanner.exe"
Name: "{group}\Uninstall WoW AH Scanner"; Filename: "{uninstallexe}"
Name: "{userdesktop}\WoW AH Scanner"; Filename: "{app}\WoW AH Scanner.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\WoW AH Scanner.exe"; Description: "Start WoW AH Scanner"; Flags: nowait postinstall skipifsilent
; Automatic updates install silently: start the app again afterwards.
Filename: "{app}\WoW AH Scanner.exe"; Flags: nowait; Check: WizardSilent

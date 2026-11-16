; The Windows installer (Inno Setup 6), made from the one-file build dist\NetworkMapper.exe:
;   iscc /DAppVersion=1.0.0 /DOutputName=NetworkMapper-Windows-Setup packaging\windows_installer.iss
; It installs the app in Program Files, adds it to the Start menu (and, if chosen, the desktop),
; and lists it in Settings > Apps with an uninstaller.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef OutputName
  #define OutputName "NetworkMapper-Windows-Setup"
#endif

[Setup]
AppId={{8B3E5B1C-6F2D-4C8A-9E3B-2D7A51C40B21}
AppName=Network Mapper
AppVersion={#AppVersion}
AppVerName=Network Mapper {#AppVersion}
AppPublisher=Network Mapper
AppPublisherURL=https://github.com/bacoj913/Network-Mapper
DefaultDirName={autopf}\Network Mapper
DefaultGroupName=Network Mapper
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename={#OutputName}
SetupIconFile=..\dist\icon.ico
UninstallDisplayIcon={app}\NetworkMapper.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; The app reads the network with raw sockets: it runs as administrator when asked (see the
; README); installing itself needs administrator rights for Program Files.
PrivilegesRequired=admin

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\NetworkMapper.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Network Mapper"; Filename: "{app}\NetworkMapper.exe"
Name: "{group}\Uninstall Network Mapper"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Network Mapper"; Filename: "{app}\NetworkMapper.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\NetworkMapper.exe"; Description: "Open Network Mapper"; Flags: nowait postinstall skipifsilent

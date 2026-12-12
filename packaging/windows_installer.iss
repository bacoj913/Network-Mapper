; The Windows installer (Inno Setup 6), made from the one-file build dist\NetworkMapper.exe:
;   iscc /DAppVersion=1.0.0 /DOutputName=NetworkMapper-Windows-Setup packaging\windows_installer.iss
; It installs the app in Program Files, adds it to the Start menu (and, if chosen, the desktop),
; lists it in Settings > Apps with an uninstaller, opens .nmprofile company profiles with it,
; lets its discovery through Windows Firewall, and (if chosen) downloads Npcap for Milan / AVB.
; A running Network Mapper is closed first (AppMutex: the app holds that mutex while it runs).

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef OutputName
  #define OutputName "NetworkMapper-Windows-Setup"
#endif
; Npcap's own installer, from npcap.com (its license does not allow including it here). The
; build checks that this address works; a newer version can be set with /DNpcapVersion=.
#ifndef NpcapVersion
  #define NpcapVersion "1.80"
#endif
#define NpcapUrl "https://npcap.com/dist/npcap-" + NpcapVersion + ".exe"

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
LicenseFile=..\LICENSE
; Close a running Network Mapper before files are replaced or removed.
AppMutex=NetworkMapperRunning
CloseApplications=yes
RestartApplications=no
; .nmprofile, .nmmap and .nmdesign files open with the app.
ChangesAssociations=yes
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Network Mapper
; A log of each install: %TEMP%\Setup Log <date> #<n>.txt
SetupLogging=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "npcap"; Description: "Download and install Npcap from npcap.com (needed for Milan / AVB)"; GroupDescription: "Milan / AVB:"; Check: not NpcapInstalled

[Files]
Source: "..\dist\NetworkMapper.exe"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
Root: HKA; Subkey: "Software\Classes\.nmprofile"; ValueType: string; ValueData: "NetworkMapper.Profile"; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Profile"; ValueType: string; ValueData: "Network Mapper Company Profile"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Profile\DefaultIcon"; ValueType: string; ValueData: "{app}\NetworkMapper.exe,0"
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Profile\shell\open\command"; ValueType: string; ValueData: """{app}\NetworkMapper.exe"" ""%1"""
Root: HKA; Subkey: "Software\Classes\.nmmap"; ValueType: string; ValueData: "NetworkMapper.Map"; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Map"; ValueType: string; ValueData: "Network Mapper Map"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Map\DefaultIcon"; ValueType: string; ValueData: "{app}\NetworkMapper.exe,0"
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Map\shell\open\command"; ValueType: string; ValueData: """{app}\NetworkMapper.exe"" ""%1"""
Root: HKA; Subkey: "Software\Classes\.nmdesign"; ValueType: string; ValueData: "NetworkMapper.Design"; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Design"; ValueType: string; ValueData: "Network Mapper Offline Design"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Design\DefaultIcon"; ValueType: string; ValueData: "{app}\NetworkMapper.exe,0"
Root: HKA; Subkey: "Software\Classes\NetworkMapper.Design\shell\open\command"; ValueType: string; ValueData: """{app}\NetworkMapper.exe"" ""%1"""

[Icons]
Name: "{group}\Network Mapper"; Filename: "{app}\NetworkMapper.exe"
Name: "{group}\Uninstall Network Mapper"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Network Mapper"; Filename: "{app}\NetworkMapper.exe"; Tasks: desktopicon

[Run]
; Discovery (mDNS, Dante heartbeats, PTP, SAP, SNMP answers) let through Windows Firewall on every
; network type: audio networks are often classed as Public. The old rule is removed first.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Network Mapper"""; Flags: runhidden; StatusMsg: "Setting up Windows Firewall..."
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""Network Mapper"" dir=in action=allow program=""{app}\NetworkMapper.exe"" enable=yes profile=any"; Flags: runhidden
Filename: "{app}\NetworkMapper.exe"; Description: "Open Network Mapper"; Flags: nowait postinstall skipifsilent
; An update installed by the app itself (silently, with /LAUNCH=1): the app opens again.
Filename: "{app}\NetworkMapper.exe"; Flags: nowait; Check: LaunchAfterUpdate

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Network Mapper"""; Flags: runhidden; RunOnceId: "RemoveFirewallRule"

[Code]
function LaunchAfterUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:LAUNCH|0}') = '1');
end;

function NpcapInstalled: Boolean;
begin
  Result := DirExists(ExpandConstant('{sys}\Npcap')) or
            RegKeyExists(HKLM, 'SOFTWARE\Npcap');
end;

// Npcap (if chosen): its installer downloaded from npcap.com and run, for the user to click
// through (the free Npcap cannot be installed silently). If the download fails, its download
// page opens instead.
procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  // (Not in a silent installation: Npcap's own installer asks questions.)
  if (CurStep = ssPostInstall) and WizardIsTaskSelected('npcap') and not WizardSilent then
  begin
    try
      DownloadTemporaryFile('{#NpcapUrl}', 'npcap-setup.exe', '', nil);
      if not Exec(ExpandConstant('{tmp}\npcap-setup.exe'), '', '', SW_SHOW,
                  ewWaitUntilTerminated, Code) then
        ShellExec('open', 'https://npcap.com/#download', '', '', SW_SHOW, ewNoWait, Code);
    except
      MsgBox('Npcap could not be downloaded (' + GetExceptionMessage + '). Its download ' +
             'page opens now: install it from there for Milan / AVB.', mbInformation, MB_OK);
      ShellExec('open', 'https://npcap.com/#download', '', '', SW_SHOW, ewNoWait, Code);
    end;
  end;
end;

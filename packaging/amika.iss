; Prototype compiler input; the release gate stays closed until approved assets/notices exist.
#ifndef BundleDir
  #define BundleDir "..\dist\Amika"
#endif

[Setup]
AppId={{95A862BF-6F5C-48A2-BB95-5D131D06E91A}
AppName=Amika Python Prototype
AppVersion=0.1.0
DefaultDirName={localappdata}\Programs\AmikaPrototype
DefaultGroupName=Amika Python Prototype
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputDir=..\dist-installer
OutputBaseFilename=Amika Prototype Setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\Amika.exe
WizardStyle=modern

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Amika Python Prototype"; Filename: "{app}\Amika.exe"
Name: "{autodesktop}\Amika Python Prototype"; Filename: "{app}\Amika.exe"

[Run]
Filename: "{app}\Amika.exe"; Description: "Launch Amika prototype"; Flags: nowait postinstall skipifsilent

; Uninstall intentionally has no user-data delete entries. Release needs an explicit removal choice.

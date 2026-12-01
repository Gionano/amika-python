; Prototype or release installer input; release builds require -DReleaseBuild
; after assets/manifest.json has releaseApproved: true and LGPL codec audit passes.
#ifndef BundleDir
  #define BundleDir "..\dist\Amika"
#endif

#ifdef ReleaseBuild
  #define AmikaAppId "{{E6F4C8A2-7D3B-4B9E-9A12-5C8F1D3E7B42}"
  #define AmikaAppName "Amika"
  #define AmikaAppMutex "Local\Amika.Launcher"
  #define AmikaInstallDir "{localappdata}\Programs\Amika"
  #define AmikaDataDir "{localappdata}\Amika"
  #define AmikaOutputName "Amika Setup"
  #define AmikaLaunchDesc "Launch Amika"
  #define AmikaDataLabel "Amika data"
  #define AmikaRemoveDataFlag "--remove-user-data"
#else
  #define AmikaAppId "{{95A862BF-6F5C-48A2-BB95-5D131D06E91A}"
  #define AmikaAppName "Amika Python Prototype"
  #define AmikaAppMutex "Local\AmikaPythonPrototype.Launcher"
  #define AmikaInstallDir "{localappdata}\Programs\AmikaPrototype"
  #define AmikaDataDir "{localappdata}\AmikaPythonPrototype"
  #define AmikaOutputName "Amika Prototype Setup"
  #define AmikaLaunchDesc "Launch Amika prototype"
  #define AmikaDataLabel "Amika prototype data"
  #define AmikaRemoveDataFlag "--remove-prototype-data"
#endif

#ifndef AppVersion
  #define AppVersion "0.1.18"
#endif

[Setup]
AppId={#AmikaAppId}
AppName={#AmikaAppName}
AppVersion={#AppVersion}
AppMutex={#AmikaAppMutex}
DefaultDirName={#AmikaInstallDir}
DefaultGroupName={#AmikaAppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputDir=..\dist-installer
OutputBaseFilename={#AmikaOutputName}
Compression=lzma2
SolidCompression=yes
SetupIconFile=..\src\amika\ui\icons\icon.ico
UninstallDisplayIcon={app}\Amika.exe
WizardStyle=modern

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AmikaAppName}"; Filename: "{app}\Amika.exe"
Name: "{autodesktop}\{#AmikaAppName}"; Filename: "{app}\Amika.exe"

[Run]
Filename: "{app}\Amika.exe"; Description: "{#AmikaLaunchDesc}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\Amika.exe"; Parameters: "--remove-windows-startup"; Flags: runhidden skipifdoesntexist; RunOnceId: "RemoveAmikaWindowsStartup"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExitCode: Integer;
begin
  if (CurUninstallStep <> usUninstall) or UninstallSilent then
    Exit;
  if MsgBox(
    'Permanently remove {#AmikaDataLabel} for this Windows account?' + #13#10#13#10 +
    'This includes saved settings, credentials, memory, generated photos and managed engines in:' + #13#10 +
    ExpandConstant('{#AmikaDataDir}'),
    mbConfirmation, MB_YESNO or MB_DEFBUTTON2) <> IDYES then
    Exit;
  if not Exec(ExpandConstant('{app}\Amika.exe'), '{#AmikaRemoveDataFlag}', '',
    SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
  begin
    MsgBox('Amika could not remove all data. Close Amika and its managed engines, then try again. ' +
      'The uninstall has stopped. Any remaining data is still in the data folder.', mbError, MB_OK);
    Abort;
  end;
end;

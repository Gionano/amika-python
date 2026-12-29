; Prototype or release installer input; release builds require -DReleaseBuild
; after assets/manifest.json has releaseApproved: true and LGPL codec audit passes.
#ifndef BundleDir
  #define BundleDir "..\dist\Amika"
#endif

#ifdef ReleaseBuild
  #define AmikaAppId "{{E6F4C8A2-7D3B-4B9E-9A12-5C8F1D3E7B42}"
  #define AmikaAppName "Amika"
  #define AmikaTaskbarId "Amika.Desktop"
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
  #define AmikaTaskbarId "Amika.Desktop.Prototype"
  #define AmikaAppMutex "Local\AmikaPythonPrototype.Launcher"
  #define AmikaInstallDir "{localappdata}\Programs\AmikaPrototype"
  #define AmikaDataDir "{localappdata}\AmikaPythonPrototype"
  #define AmikaOutputName "Amika Prototype Setup"
  #define AmikaLaunchDesc "Launch Amika prototype"
  #define AmikaDataLabel "Amika prototype data"
  #define AmikaRemoveDataFlag "--remove-prototype-data"
#endif

#ifndef AppVersion
  #define AppVersion "0.1.24"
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
#ifdef ReleaseBuild
OutputBaseFilename={#AmikaOutputName}
#else
OutputBaseFilename={#AmikaOutputName} {#AppVersion}
#endif
Compression=lzma2
SolidCompression=yes
SetupIconFile=..\src\amika\ui\icons\icon.ico
UninstallDisplayIcon={app}\Amika.exe
WizardStyle=modern
UsePreviousSetupType=no

[Types]
Name: "minimal"; Description: "Amika core only"
Name: "full"; Description: "Amika with all optional component reviews"
Name: "custom"; Description: "Choose components"; Flags: iscustom

[Components]
Name: "core"; Description: "Amika core (required)"; Types: minimal full custom; Flags: fixed
Name: "sdcpp"; Description: "Local image generation (sd.cpp + Qwen Image, 11.3-12.1 GiB)"; Types: full; Check: FreshInstall
Name: "sdcpp\auto"; Description: "Automatic GPU selection (recommended)"; Types: full; Flags: exclusive; Check: FreshInstall
Name: "sdcpp\cuda12"; Description: "CUDA 12 (NVIDIA)"; Flags: exclusive; Check: FreshInstall
Name: "sdcpp\vulkan"; Description: "Vulkan"; Flags: exclusive; Check: FreshInstall
Name: "comfyui"; Description: "ComfyUI portable + GGUF + Qwen Image (16.1 GiB)"; Types: full; Check: FreshInstall

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Components: core; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AmikaAppName}"; Filename: "{app}\Amika.exe"; AppUserModelID: "{#AmikaTaskbarId}"
Name: "{autodesktop}\{#AmikaAppName}"; Filename: "{app}\Amika.exe"; AppUserModelID: "{#AmikaTaskbarId}"

[Run]
Filename: "{app}\Amika.exe"; Parameters: "--after-component-setup"; Components: sdcpp or comfyui; Description: "{#AmikaLaunchDesc}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Amika.exe"; Parameters: "{code:CoreLaunchArgs}"; Components: not (sdcpp or comfyui); Description: "{#AmikaLaunchDesc}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\Amika.exe"; Parameters: "--remove-windows-startup"; Flags: runhidden skipifdoesntexist; RunOnceId: "RemoveAmikaWindowsStartup"

[Code]
var
  ModelStoragePage: TInputDirWizardPage;
  StorageSpace: TNewStaticText;
  PreviousDir: String;
  Upgrading: Boolean;

function GetDriveType(Root: String): Integer;
  external 'GetDriveTypeW@kernel32.dll stdcall';
function GetPathAttributes(Path: String): Integer;
  external 'GetFileAttributesW@kernel32.dll stdcall';
function NewTempFile(Dir, Prefix: String; Unique: Cardinal; Buffer: String): Cardinal;
  external 'GetTempFileNameW@kernel32.dll stdcall';
function ReplaceFile(Source, Dest: String; Flags: Cardinal): Boolean;
  external 'MoveFileExW@kernel32.dll stdcall';

function HasOptionalComponents: Boolean;
begin
  Result := not Upgrading and
    (WizardIsComponentSelected('sdcpp') or WizardIsComponentSelected('comfyui'));
end;

function CoreLaunchArgs(Param: String): String;
begin
  Result := '';
  if Upgrading then Result := '--after-update';
end;

function RegisteredInstall: Boolean;
var
  Subkey: String;
begin
  Subkey := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
    ExpandConstant('{#AmikaAppId}') + '_is1';
  Result := RegQueryStringValue(HKCU, Subkey, 'InstallLocation', PreviousDir) and
    (PreviousDir <> '') and FileExists(AddBackslash(PreviousDir) + 'Amika.exe');
end;

function LocalDrive(Folder: String): Boolean;
var
  DriveType: Integer;
begin
  Result := False;
  if (Length(Folder) < 3) or (Copy(Folder, 2, 2) <> ':\') or
     (Pos(Uppercase(Copy(Folder, 1, 1)), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ') = 0) then
    Exit;
  DriveType := GetDriveType(Copy(Folder, 1, 3));
  Result := (DriveType = 2) or (DriveType = 3) or (DriveType = 6);
end;

function ValidFolder(Folder: String): Boolean;
var
  I, Start, Attr: Integer;
  Part, Base: String;
begin
  Result := False;
  if (Length(Folder) <= 3) or (Length(Folder) > 1024) or not LocalDrive(Folder) then
    Exit;
  Start := 4;
  Folder := Folder + '\';
  for I := Start to Length(Folder) do
  begin
    if (Ord(Folder[I]) < 32) or (Pos(Folder[I], '<>:"/|?*') <> 0) then
      Exit;
    if Folder[I] = '\' then
    begin
      Part := Copy(Folder, Start, I - Start);
      if (Part = '') or (Length(Part) > 255) or (Folder[I-1] = '.') or (Folder[I-1] = ' ') then
        Exit;
      Base := Uppercase(Trim(Copy(Part, 1, Pos('.', Part + '.') - 1)));
      if (Base = 'CON') or (Base = 'PRN') or (Base = 'AUX') or (Base = 'NUL') or
         ((Length(Base) = 4) and ((Copy(Base, 1, 3) = 'COM') or (Copy(Base, 1, 3) = 'LPT'))
          and (Pos(Copy(Base, 4, 1), '123456789') <> 0)) then
        Exit;
      if (Start = 4) and ((Uppercase(Part) = 'WINDOWS') or (Uppercase(Part) = 'PROGRAM FILES') or
         (Uppercase(Part) = 'PROGRAM FILES (X86)') or (Uppercase(Part) = 'SYSTEM VOLUME INFORMATION') or
         (Uppercase(Part) = '$RECYCLE.BIN')) then
        Exit;
      Attr := GetPathAttributes(Copy(Folder, 1, I - 1));
      if (Attr <> -1) and (((Attr and $400) <> 0) or ((Attr and $10) = 0)) then
        Exit;
      Start := I + 1;
    end;
  end;
  Result := True;
end;

procedure UpdateStorageSpace(Sender: TObject);
var
  Folder: String;
  Free, Total: Int64;
begin
  Folder := ModelStoragePage.Values[0];
  StorageSpace.Caption := 'Choose a folder on a local drive.';
  if LocalDrive(Folder) and GetSpaceOnDisk64(Copy(Folder, 1, 3), Free, Total) then
    StorageSpace.Caption := Format('Available on %s  %d MiB', [Copy(Folder, 1, 2), Free div 1048576]);
end;

function InitializeSetup: Boolean;
begin
  { Determine eligibility before Inno applies /TYPE and /COMPONENTS. }
  Upgrading := RegisteredInstall;
  Result := True;
end;

function FreshInstall: Boolean;
begin
  Result := not Upgrading;
end;

procedure InitializeWizard;
begin
  if Upgrading then
  begin
    WizardForm.DirEdit.Text := RemoveBackslashUnlessRoot(PreviousDir);
    WizardSelectComponents('core');
  end;
  ModelStoragePage := CreateInputDirPage(wpSelectComponents, 'AI Models Storage Folder',
    'Where should Amika store local engines and models?',
    'Component Setup opens before Finish to check hardware, disk space and licenses. Downloads require your approval. ' +
    'Existing installations stay in their original folders.', False, SetupMessage(msgNewFolderName));
  ModelStoragePage.Add('Model storage folder');
  ModelStoragePage.Values[0] := ExpandConstant('{#AmikaDataDir}');
  StorageSpace := TNewStaticText.Create(ModelStoragePage);
  StorageSpace.Parent := ModelStoragePage.Surface;
  StorageSpace.Top := ModelStoragePage.Edits[0].Top + ModelStoragePage.Edits[0].Height + ScaleY(12);
  StorageSpace.Left := ModelStoragePage.Edits[0].Left;
  StorageSpace.AutoSize := True;
  ModelStoragePage.Edits[0].OnChange := @UpdateStorageSpace;
  UpdateStorageSpace(nil);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (Upgrading and ((PageID = wpSelectDir) or (PageID = wpSelectComponents))) or
            ((PageID = ModelStoragePage.ID) and not HasOptionalComponents);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if (ExpandConstant('{param:AMIKAUPDATE|0}') = '1') and
     (not WizardSilent or not Upgrading) then
    Result := 'Amika could not verify this installation. Run Setup manually to repair it.'
  else if Upgrading then
  begin
    WizardSelectComponents('core');
    if CompareText(RemoveBackslashUnlessRoot(WizardDirValue),
                   RemoveBackslashUnlessRoot(PreviousDir)) <> 0 then
      Result := 'Amika must be updated in its registered installation folder.';
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = ModelStoragePage.ID) and not WizardSilent and HasOptionalComponents then
  begin
    Result := ValidFolder(RemoveBackslashUnlessRoot(ModelStoragePage.Values[0]));
    if not Result then
      MsgBox('Select a dedicated local folder. Drive roots, network folders, links and system directories are not supported.',
        mbError, MB_OK);
  end;
end;

function WriteComponentSelection: Boolean;
var
  Folder, DataDir, Engines, VariantName, TempName, FinalName: String;
  Lines: TArrayOfString;
begin
  Result := False;
  DataDir := ExpandConstant('{#AmikaDataDir}');
  Folder := RemoveBackslashUnlessRoot(ModelStoragePage.Values[0]);
  if not ValidFolder(Folder) or not ValidFolder(DataDir) or not ForceDirectories(DataDir) then
    Exit;
  Engines := '';
  if WizardIsComponentSelected('sdcpp') then
    Engines := '"sdcpp"';
  if WizardIsComponentSelected('comfyui') then
  begin
    if Engines <> '' then Engines := Engines + ',';
    Engines := Engines + '"comfyui"';
  end;
  VariantName := 'auto';
  if WizardIsComponentSelected('sdcpp\cuda12') then VariantName := 'cuda12';
  if WizardIsComponentSelected('sdcpp\vulkan') then VariantName := 'vulkan';
  { ValidFolder rejects quotes and control characters. Escape the remaining JSON delimiter. }
  StringChangeEx(Folder, '\', '\\', True);
  SetArrayLength(Lines, 1);
  Lines[0] := '{"schemaVersion":1,"engines":[' + Engines + '],"sdcppVariant":"' +
    VariantName + '","storageDir":"' + Folder + '"}';
  FinalName := AddBackslash(DataDir) + 'pending-installer-components.json';
  TempName := StringOfChar(#0, 260);
  if NewTempFile(DataDir, 'ami', 0, TempName) = 0 then Exit;
  SetLength(TempName, Pos(#0, TempName) - 1);
  try
    if SaveStringsToUTF8FileWithoutBOM(TempName, Lines, False) then
      Result := ReplaceFile(TempName, FinalName, $9);
  finally
    if not Result then DeleteFile(TempName);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ExitCode: Integer;
  Details, Recovery: String;
begin
  if (CurStep <> ssPostInstall) or WizardSilent or not HasOptionalComponents then
    Exit;
  Recovery := #13#10#13#10 + 'Amika core is installed. Open Settings > Local engines to review or resume the components.';
  WizardForm.StatusLabel.Caption := 'Waiting for Amika Component Setup...';
  if not WriteComponentSelection then
  begin
    MsgBox('Your component choices could not be saved. Check the storage folder and permissions.' + Recovery, mbError, MB_OK);
    Exit;
  end;
  { The child runs only the review and summary. Never delegate approval to Finish. }
  if not Exec(ExpandConstant('{app}\Amika.exe'), '--component-setup-only', ExpandConstant('{app}'),
              SW_SHOWNORMAL, ewWaitUntilTerminated, ExitCode) then
    Details := 'Component Setup could not start.'
  else
    case ExitCode of
      0: begin
           WizardForm.FinishedLabel.Caption := 'Amika core and all selected components were installed and verified.';
           Exit;
         end;
      10: begin
            WizardForm.FinishedLabel.Caption := 'Amika core is installed. You skipped optional components. You can install them in Settings > Local engines.';
            Exit;
          end;
      11: Details := 'Some components are incomplete. Verified downloads are kept for recovery.';
      12: Details := 'Component installation failed. Check the component results and try again.';
      13: Details := 'Component Setup could not read the saved choices. Check the storage folder.';
    else
      Details := 'Component Setup ended unexpectedly.';
    end;
  WizardForm.FinishedLabel.Caption := Details + Recovery;
  MsgBox(Details + Recovery, mbError, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExitCode: Integer;
begin
  if (CurUninstallStep <> usUninstall) or UninstallSilent then
    Exit;
  if MsgBox(
    'Permanently remove {#AmikaDataLabel} for this Windows account?' + #13#10#13#10 +
    'This includes saved settings, credentials, memory, generated photos and managed engines in:' + #13#10 +
    ExpandConstant('{#AmikaDataDir}') + #13#10#13#10 +
    'Models and engines stored outside this folder will be kept.',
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

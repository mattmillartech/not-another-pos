; Inno Setup script for the Windows 10/11 installer. Built by packaging\ci\build-windows.ps1,
; which passes AppVersion and Payload (a folder holding napos-runtime\, a Python with the till
; installed in it).
; Installs for the signed-in account only. The till's data is kept apart and never removed.

[Setup]
AppId={{8E0B9C54-4D1B-4C0A-9D61-2F6D3A7B5E90}
AppName=Not Another POS
AppVersion={#AppVersion}
AppPublisher=Not Another POS
AppPublisherURL=https://github.com/mattmillartech/not-another-pos
DefaultDirName={localappdata}\Programs\Not Another POS
DisableProgramGroupPage=yes
; Updates and uninstalling delete folders under {app}, so where that is stays fixed.
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=not-another-pos-{#AppVersion}-windows-x64-setup
Compression=lzma2
SolidCompression=yes

[Tasks]
Name: "kiosk"; Description: "Start the till fullscreen when this account signs in"; Flags: unchecked

[InstallDelete]
; An update replaces the whole runtime, so nothing from the old version is left to import.
Type: filesandordirs; Name: "{app}\napos-runtime"
; Running setup again with the box unticked turns starting at sign-in off.
Type: files; Name: "{userstartup}\Not Another POS.lnk"; Tasks: not kiosk

[UninstallDelete]
Type: filesandordirs; Name: "{app}\napos-runtime"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\Not Another POS"; Filename: "{app}\napos-runtime\pythonw.exe"; Parameters: "-I -m napos --trial ""{localappdata}\napos\till"""; WorkingDir: "{app}"
Name: "{userstartup}\Not Another POS"; Filename: "{app}\napos-runtime\pythonw.exe"; Parameters: "-I -m napos --trial ""{localappdata}\napos\till"" --fullscreen"; WorkingDir: "{app}"; Tasks: kiosk

[Code]
{ Windows refuses to open a running program's file for writing. }
function FileInUse(Name: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if not FileExists(Name) then
    exit;
  try
    Stream := TFileStream.Create(Name, fmOpenReadWrite or fmShareDenyNone);
    Stream.Free;
  except
    Result := True;
  end;
end;

function TillIsRunning(): Boolean;
begin
  Result := FileInUse(ExpandConstant('{app}\napos-runtime\pythonw.exe')) or
    FileInUse(ExpandConstant('{app}\napos-runtime\python.exe'));
end;

{ A running till holds its files open, so updating or removing it would leave a mixture. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if TillIsRunning() then
    Result := 'Not Another POS is running. Close it, then run setup again.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := not TillIsRunning();
  if not Result then
    SuppressibleMsgBox('Not Another POS is running. Close it, then uninstall it.', mbError, MB_OK, IDOK);
end;

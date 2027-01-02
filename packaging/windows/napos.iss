; Inno Setup script for the Windows 10/11 installer. Built by packaging\ci\build-windows.ps1,
; which passes AppVersion and Payload (a folder holding napos-runtime\, a Python with the till
; installed in it).
; Installs for the signed-in account only. The till's data is kept apart and never removed.

[Setup]
AppId={{8E0B9C54-4D1B-4C0A-9D61-2F6D3A7B5E90}
AppName=Not Another POS
AppVersion={#AppVersion}
AppPublisher=Matt Millar Technology Solutions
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
ChangesEnvironment=yes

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
Name: "{userstartup}\Not Another POS"; Filename: "{app}\napos-runtime\pythonw.exe"; Parameters: "-I ""{app}\napos-kiosk-watch.pyw"" --trial ""{localappdata}\napos\till"" --fullscreen"; WorkingDir: "{app}"; Tasks: kiosk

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

function NormalizePathEntry(Entry: String): String;
begin
  Result := Lowercase(RemoveBackslashUnlessRoot(Trim(Entry)));
end;

procedure AddToUserPath(Dir: String);
var
  OrigPath, Remaining, Entry, Target, NewPath: String;
  Sep: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    if RegValueExists(HKEY_CURRENT_USER, 'Environment', 'Path') then
      exit;  { there but not readable as text: better no entry than a PATH written over }
    OrigPath := '';
  end;
  Target := NormalizePathEntry(Dir);
  Remaining := OrigPath;
  while Remaining <> '' do
  begin
    Sep := Pos(';', Remaining);
    if Sep > 0 then
    begin
      Entry := Copy(Remaining, 1, Sep - 1);
      Delete(Remaining, 1, Sep);
    end
    else
    begin
      Entry := Remaining;
      Remaining := '';
    end;
    if NormalizePathEntry(Entry) = Target then
      exit;
  end;
  if Trim(OrigPath) = '' then
    NewPath := Dir
  else if OrigPath[Length(OrigPath)] = ';' then
    NewPath := OrigPath + Dir
  else
    NewPath := OrigPath + ';' + Dir;
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath);
end;

procedure RemoveFromUserPath(Dir: String);
var
  OrigPath, Remaining, Entry, Target, NewPath: String;
  Sep: Integer;
  Found: Boolean;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
    exit;
  Target := NormalizePathEntry(Dir);
  Remaining := OrigPath;
  NewPath := '';
  Found := False;
  while Remaining <> '' do
  begin
    Sep := Pos(';', Remaining);
    if Sep > 0 then
    begin
      Entry := Copy(Remaining, 1, Sep - 1);
      Delete(Remaining, 1, Sep);
    end
    else
    begin
      Entry := Remaining;
      Remaining := '';
    end;
    if NormalizePathEntry(Entry) = Target then
      Found := True
    else if Trim(Entry) <> '' then
    begin
      if NewPath <> '' then
        NewPath := NewPath + ';';
      NewPath := NewPath + Entry;
    end;
  end;
  if Found then
    RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    AddToUserPath(ExpandConstant('{app}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    RemoveFromUserPath(ExpandConstant('{app}'));
end;

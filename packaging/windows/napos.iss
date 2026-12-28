; Inno Setup script for the Windows 10/11 installer. Built by packaging\ci\build-windows.ps1,
; which passes AppVersion and Payload (a folder holding python\ with the till installed in it).
; Installs for the signed-in account only. The till's data is kept apart and never removed.

[Setup]
AppId={{8E0B9C54-4D1B-4C0A-9D61-2F6D3A7B5E90}
AppName=Not Another POS
AppVersion={#AppVersion}
AppPublisher=Not Another POS
AppPublisherURL=https://github.com/mattmillartech/not-another-pos
DefaultDirName={localappdata}\Programs\Not Another POS
DisableProgramGroupPage=yes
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
Type: filesandordirs; Name: "{app}\python"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\Not Another POS"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m napos --trial ""{localappdata}\napos\till"""; WorkingDir: "{app}"
Name: "{userstartup}\Not Another POS"; Filename: "{app}\python\pythonw.exe"; Parameters: "-I -m napos --trial ""{localappdata}\napos\till"" --fullscreen"; WorkingDir: "{app}"; Tasks: kiosk

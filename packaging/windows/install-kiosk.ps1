<#
.SYNOPSIS
    Starter Windows 10/11 installer for Not Another POS in fullscreen kiosk mode.

.DESCRIPTION
    Installs not-another-pos into a per-user Python virtual environment and
    creates a Windows Startup folder shortcut that launches:
        napos-gui --trial <DataDir> --fullscreen

    Keep DataDir inside the till user's private profile directory (default:
    %LOCALAPPDATA%\napos\till). Never store database passwords or key file
    paths in the shortcut or installer arguments.
#>
[CmdletBinding()]
param(
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA "napos\till"),
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "napos\venv"),
    [string]$PackageSource = "."
)

$ErrorActionPreference = "Stop"

# Verify Python 3.12+ is available
$python = Get-Command python -ErrorAction Stop
& $python.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.12 or newer is required."
}

# Create virtual environment and install not-another-pos
& $python.Source -m venv $InstallDir
$venvPython = Join-Path $InstallDir "Scripts\python.exe"
$naposExe = Join-Path $InstallDir "Scripts\napos-gui.exe"

& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install $PackageSource
if ($LASTEXITCODE -ne 0) {
    throw "Installing Not Another POS failed."
}

if (-not (Test-Path $naposExe)) {
    throw "Expected entry point not found: $naposExe"
}

# Create the till data directory inside the user's private profile if missing
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

# Create Startup shortcut for fullscreen kiosk launch
$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "Not Another POS.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $naposExe
$DataDir = (Resolve-Path -LiteralPath $DataDir).ProviderPath
# Windows doubles backslashes immediately before a closing argument quote.
$quotedDataDir = $DataDir -replace '(\\+)$', '$1$1'
$shortcut.Arguments = "--trial `"$quotedDataDir`" --fullscreen"
$shortcut.WorkingDirectory = $DataDir
$shortcut.Description = "Not Another POS (fullscreen kiosk)"
$shortcut.Save()

Write-Output "Installed Not Another POS into $InstallDir"
Write-Output "Created Startup shortcut: $shortcutPath"
Write-Output "Till data directory: $DataDir"

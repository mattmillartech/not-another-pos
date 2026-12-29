<#
.SYNOPSIS
    Starter Windows 10/11 installer for Not Another POS in fullscreen kiosk mode.

.DESCRIPTION
    Installs not-another-pos into a per-user Python virtual environment and
    creates a Windows Startup folder shortcut that launches:
        pythonw.exe -I -m napos --trial <DataDir> --fullscreen

    Keep DataDir inside the till user's private profile directory (default:
    %LOCALAPPDATA%\napos\till). Never store database passwords or key file
    paths in the shortcut or installer arguments.
#>
[CmdletBinding()]
param(
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA "napos\till"),
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "napos\venv"),
    [string]$PackageSource = (Join-Path $PSScriptRoot "..\..")
)

$ErrorActionPreference = "Stop"

# Verify Python 3.12+ is available
$python = Get-Command python -ErrorAction Stop
& $python.Source -I -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.12 or newer is required."
}

# Create virtual environment and install not-another-pos
& $python.Source -I -m venv $InstallDir
if ($LASTEXITCODE -ne 0) { throw "Creating the kiosk environment failed." }
$venvPython = Join-Path $InstallDir "Scripts\python.exe"
$naposExe = Join-Path $InstallDir "Scripts\pythonw.exe"

$build = Join-Path ([IO.Path]::GetTempPath()) ([IO.Path]::GetRandomFileName())
New-Item -ItemType Directory -Path $build | Out-Null
try {
    $requirements = Join-Path $build "requirements.txt"
    uv export --project $PackageSource --locked --no-dev --no-emit-project --quiet -o $requirements
    if ($LASTEXITCODE -ne 0) { throw "Exporting locked dependencies failed." }
    & $venvPython -I -m pip --isolated install --force-reinstall --only-binary=:all: --require-hashes -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "Installing locked dependencies failed." }
    uv build --wheel --out-dir $build $PackageSource
    if ($LASTEXITCODE -ne 0) { throw "Building Not Another POS failed." }
    $wheel = Get-ChildItem -LiteralPath $build -Filter "not_another_pos-*.whl" -File
    if (@($wheel).Count -ne 1) { throw "Expected one local application wheel." }
    & $venvPython -I -m pip --isolated install --no-index --no-deps --force-reinstall $wheel.FullName
    if ($LASTEXITCODE -ne 0) { throw "Installing Not Another POS failed." }
} finally {
    Remove-Item -LiteralPath $build -Recurse -Force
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
$shortcut.Arguments = "-I -m napos --trial `"$quotedDataDir`" --fullscreen"
$shortcut.WorkingDirectory = $DataDir
$shortcut.Description = "Not Another POS (fullscreen kiosk)"
$shortcut.Save()

Write-Output "Installed Not Another POS into $InstallDir"
Write-Output "Created Startup shortcut: $shortcutPath"
Write-Output "Till data directory: $DataDir"

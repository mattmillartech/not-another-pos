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

# Verify uv is available
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
    throw "uv is required to export locked dependencies and install Not Another POS."
}

# Validate PackageSource before creating the virtual environment
if ([string]::IsNullOrWhiteSpace($PackageSource)) {
    throw "PackageSource must be a Not Another POS checkout directory or .whl file."
}
$wheelPath = $null
if (Test-Path -LiteralPath $PackageSource -PathType Container) {
    $projectDir = (Resolve-Path -LiteralPath $PackageSource).ProviderPath
    if (-not (Test-Path -LiteralPath (Join-Path $projectDir "pyproject.toml") -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $projectDir "uv.lock") -PathType Leaf)) {
        throw "PackageSource directory must contain pyproject.toml and uv.lock: $PackageSource"
    }
    $isWheelSource = $false
} elseif ((Test-Path -LiteralPath $PackageSource -PathType Leaf) -and ($PackageSource -like "*.whl")) {
    $wheelPath = (Resolve-Path -LiteralPath $PackageSource).ProviderPath
    if ([IO.Path]::GetFileName($wheelPath) -notlike "not_another_pos-*.whl") {
        throw "Expected a Not Another POS wheel."
    }
    $projectDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).ProviderPath
    if (-not (Test-Path -LiteralPath (Join-Path $projectDir "uv.lock") -PathType Leaf)) {
        throw "Could not find uv.lock in repository root: $projectDir"
    }
    $isWheelSource = $true
} else {
    throw "PackageSource must be a Not Another POS checkout directory or .whl file: $PackageSource"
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
    & $uv.Source export --project $projectDir --locked --no-dev --no-emit-project --quiet -o $requirements
    if ($LASTEXITCODE -ne 0) { throw "Exporting locked dependencies failed." }
    & $venvPython -I -m pip --isolated install --disable-pip-version-check --force-reinstall --only-binary=:all: --require-hashes -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "Installing locked dependencies failed." }
    if (-not $isWheelSource) {
        $buildConstraints = Join-Path $build "build-constraints.txt"
        & $uv.Source export --project $projectDir --locked --only-group build --no-emit-project --quiet -o $buildConstraints
        if ($LASTEXITCODE -ne 0) { throw "Exporting locked build dependencies failed." }
        & $uv.Source build --wheel --build-constraints $buildConstraints --require-build-hashes --out-dir $build $projectDir
        if ($LASTEXITCODE -ne 0) { throw "Building Not Another POS failed." }
        $wheel = Get-ChildItem -LiteralPath $build -Filter "not_another_pos-*.whl" -File
        if (@($wheel).Count -ne 1) { throw "Expected one local application wheel." }
        $wheelPath = $wheel.FullName
    }
    & $venvPython -I -m pip --isolated install --disable-pip-version-check --no-index --no-deps --force-reinstall $wheelPath
    if ($LASTEXITCODE -ne 0) { throw "Installing Not Another POS failed." }
    & $venvPython -I -m pip --isolated check
    if ($LASTEXITCODE -ne 0) { throw "Application dependencies do not match the installed environment." }
    & $venvPython -I -c "from importlib.metadata import version; version('not-another-pos'); import napos.__main__"
    if ($LASTEXITCODE -ne 0) { throw "The installed application cannot start." }
} finally {
    if (Test-Path -LiteralPath $build) {
        Remove-Item -LiteralPath $build -Recurse -Force
    }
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

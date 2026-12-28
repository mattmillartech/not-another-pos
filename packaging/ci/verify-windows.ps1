# Install the built Windows installer for this account and verify the installed till.
#   verify-windows.ps1 -Installer path\to\setup.exe
# For a throwaway machine such as a CI runner: it uninstalls at the end.
param([Parameter(Mandatory = $true)][string]$Installer)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

$app = Join-Path $env:LOCALAPPDATA "Programs\Not Another POS"
$data = Join-Path $env:LOCALAPPDATA "napos\till"
if (Test-Path $data) { throw "$data already exists. This check is for a clean machine." }

$setup = Start-Process -FilePath (Resolve-Path $Installer).Path -Wait -PassThru `
    -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/TASKS=kiosk"
if ($setup.ExitCode -ne 0) { throw "The installer exited with $($setup.ExitCode)." }

# Work away from the checkout, with no other Python on PATH.
$work = Join-Path $env:TEMP "napos-check"
New-Item -ItemType Directory -Force -Path $work | Out-Null
Copy-Item "$PSScriptRoot\check_installed.py" $work
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
Set-Location $work
$python = "$app\python\python.exe"

$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QUICK_BACKEND = "software"
& $python -I "$work\check_installed.py" $app driver
Remove-Item Env:QT_QPA_PLATFORM

# Start exactly what the kiosk shortcut starts.
$startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Not Another POS.lnk"
$menu = Join-Path ([Environment]::GetFolderPath("Programs")) "Not Another POS.lnk"
if (-not (Test-Path $menu)) { throw "There is no Start menu shortcut at $menu." }
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($startup)
if ($shortcut.TargetPath -ne "$app\python\pythonw.exe") { throw "The Startup shortcut runs $($shortcut.TargetPath)." }
$till = Start-Process -FilePath $shortcut.TargetPath -ArgumentList $shortcut.Arguments -PassThru
try {
    $used = $null
    # rule20-signal: ends on the till's window, its error dialog, the process exiting, or the
    # process using no CPU between two looks while no window has appeared.
    while ($true) {
        $till.Refresh()
        if ($till.HasExited) { throw "The till exited with $($till.ExitCode) before opening its window." }
        if ($till.MainWindowTitle -eq "Not Another POS (trial)") { break }
        if ($till.MainWindowTitle -eq "Not Another POS") { throw "The till showed an error dialog." }
        $now = $till.TotalProcessorTime
        if ($now -eq $used) { throw "The till stopped working without opening its window." }
        $used = $now
        # Ten seconds: several times the whole start of the installed screens, measured at
        # about 2 s offscreen on Linux, so a till still loading has always used more CPU time.
        Start-Sleep -Seconds 10
    }
    Write-Host "ok: the installed till opened its window"
}
finally {
    if (-not $till.HasExited) {
        Stop-Process -Id $till.Id -Force
        $till.WaitForExit()
    }
}
& $python -I "$work\check_installed.py" $app till $data

# Uninstalling must leave the till's data alone. The uninstaller hands over to a copy of
# itself, so wait for that copy too.
Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
if (Test-Path "$app\python\python.exe") { throw "Uninstalling left the program behind." }
if (-not (Test-Path "$data\till.db")) { throw "Uninstalling removed the till's data." }
if (Test-Path $startup) { throw "Uninstalling left the Startup shortcut." }
if (Test-Path $menu) { throw "Uninstalling left the Start menu shortcut." }
Write-Host "ok: Windows installer verified"

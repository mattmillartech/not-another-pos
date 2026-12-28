#Requires -Version 7.4
# Install the built Windows installer for this account and verify the installed till.
#   verify-windows.ps1 -Installer path\to\setup.exe
# For a throwaway machine such as a CI runner: it uninstalls at the end.
param([Parameter(Mandatory = $true)][string]$Installer)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

$app = Join-Path $env:LOCALAPPDATA "Programs\Not Another POS"
$data = Join-Path $env:LOCALAPPDATA "napos\till"
if (Test-Path $data) { throw "$data already exists. This check is for a clean machine." }

$setupFile = (Resolve-Path $Installer).Path
$quiet = "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
$setup = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/TASKS=kiosk")
if ($setup.ExitCode -ne 0) { throw "The installer exited with $($setup.ExitCode)." }

# Work away from the checkout, with no other Python on PATH.
$work = Join-Path $env:TEMP "napos-check"
New-Item -ItemType Directory -Force -Path $work | Out-Null
Copy-Item "$PSScriptRoot\check_installed.py" $work
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
Set-Location $work
$python = "$app\napos-runtime\python.exe"
if (Test-Path "$app\napos-runtime\left-by-an-earlier-build.txt") {
    throw "The installer carries files left over from an earlier build."
}

$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QUICK_BACKEND = "software"
& $python -I "$work\check_installed.py" $app driver
Remove-Item Env:QT_QPA_PLATFORM

# Start exactly what the kiosk shortcut starts.
$startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Not Another POS.lnk"
$menu = Join-Path ([Environment]::GetFolderPath("Programs")) "Not Another POS.lnk"
if (-not (Test-Path $menu)) { throw "There is no Start menu shortcut at $menu." }
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($startup)
if ($shortcut.TargetPath -ne "$app\napos-runtime\pythonw.exe") { throw "The Startup shortcut runs $($shortcut.TargetPath)." }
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

    # With the till open, neither uninstalling nor setting up again may touch it.
    Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList $quiet
    if (-not (Test-Path "$app\unins000.exe") -or -not (Test-Path "$app\napos-runtime\Lib\os.py")) {
        throw "Uninstalling went ahead while the till was running."
    }
    $again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList $quiet
    if ($again.ExitCode -eq 0) { throw "Setup went ahead while the till was running." }
    $till.Refresh()
    if ($till.HasExited) { throw "Setup or uninstalling closed the running till." }
    Write-Host "ok: a running till is left alone"
}
finally {
    if (-not $till.HasExited) {
        Stop-Process -Id $till.Id -Force
        $till.WaitForExit()
    }
}
& $python -I "$work\check_installed.py" $app till $data

# Setting up again with the kiosk box unticked removes the Startup shortcut.
$again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/MERGETASKS=!kiosk")
if ($again.ExitCode -ne 0) { throw "Setting up again exited with $($again.ExitCode)." }
if (Test-Path $startup) { throw "Setting up again without the kiosk task left the Startup shortcut." }
# Put it back, so that uninstalling is seen to remove it.
$again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/TASKS=kiosk")
if (-not (Test-Path $startup)) { throw "Ticking the kiosk task again made no Startup shortcut." }

# Uninstalling must leave the till's data alone. The uninstaller hands over to a copy of
# itself, so wait for that copy too.
Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList $quiet
if (Test-Path "$app\napos-runtime") { throw "Uninstalling left the program behind." }
if (-not (Test-Path "$data\till.db")) { throw "Uninstalling removed the till's data." }
if (Test-Path $startup) { throw "Uninstalling left the Startup shortcut." }
if (Test-Path $menu) { throw "Uninstalling left the Start menu shortcut." }
Write-Host "ok: Windows installer verified"

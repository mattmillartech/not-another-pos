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

function Get-UserPathEntry {
    $raw = [Environment]::GetEnvironmentVariable("Path", "User")
    if ([string]::IsNullOrWhiteSpace($raw)) { return @() }
    return @(
        $raw.Split(';') |
            ForEach-Object { $_.Trim().TrimEnd('\') } |
            Where-Object { $_ -ne "" }
    )
}

function Assert-UserPathCount([int]$Expected, [string]$Context) {
    $count = @((Get-UserPathEntry) | Where-Object { $_ -ieq $app }).Count
    if ($count -ne $Expected) {
        throw "Expected HKCU\Environment\Path to contain $app $Expected time(s) $Context, found $count."
    }
}

function Wait-ChildTillWindow {
    param(
        [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Supervisor,
        [int]$ExcludePid = 0
    )
    $deadline = (Get-Date).AddSeconds(30)
    $child = $null
    while ($null -eq $child) {
        $Supervisor.Refresh()
        if ($Supervisor.HasExited) {
            throw "The kiosk supervisor exited with $($Supervisor.ExitCode) before starting the till."
        }
        # Ignore short-lived helper subprocesses (e.g. whoami.exe / icacls.exe during crash logging).
        $children = @(
            Get-CimInstance Win32_Process -Filter "ParentProcessId = $($Supervisor.Id)" |
                Where-Object {
                    $_.ProcessId -ne $ExcludePid -and
                    $_.Name -ieq "pythonw.exe" -and
                    -not [string]::IsNullOrWhiteSpace($_.CommandLine) -and
                    $_.CommandLine -match '(^|\s)-m\s+napos(\s|$)'
                }
        )
        if ($children.Count -gt 0) {
            $child = Get-Process -Id $children[0].ProcessId -ErrorAction SilentlyContinue
            if ($null -ne $child) {
                # A process found by its id holds no handle until asked for one, and without it
                # the exit code cannot be read once the process has gone.
                $null = $child.Handle
                break
            }
        }
        if ((Get-Date) -ge $deadline) {
            throw "The kiosk supervisor did not start a till process within 30 seconds."
        }
        Start-Sleep -Milliseconds 250
    }
    $spawnedAt = Get-Date
    $used = $null
    # rule20-signal: ends on the till's window, its error dialog, the process exiting, or the
    # process using no CPU between two looks while no window has appeared.
    while ($true) {
        $Supervisor.Refresh()
        if ($Supervisor.HasExited) {
            throw "The kiosk supervisor exited with $($Supervisor.ExitCode) before the till opened its window."
        }
        $child.Refresh()
        if ($child.HasExited) { throw "The till exited with $($child.ExitCode) before opening its window." }
        if ($child.MainWindowTitle -eq "Not Another POS (trial)") {
            return [pscustomobject]@{ Process = $child; SpawnedAt = $spawnedAt }
        }
        if ($child.MainWindowTitle -eq "Not Another POS") { throw "The till showed an error dialog." }
        $now = $child.TotalProcessorTime
        if ($now -eq $used) { throw "The till stopped working without opening its window." }
        $used = $now
        # Ten seconds: several times the whole start of the installed screens, measured at
        # about 2 s offscreen on Linux, so a till still loading has always used more CPU time.
        Start-Sleep -Seconds 10
    }
}

$setupFile = (Resolve-Path $Installer).Path
$quiet = "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
$setup = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/TASKS=kiosk")
if ($setup.ExitCode -ne 0) { throw "The installer exited with $($setup.ExitCode)." }

if (-not (Test-Path "$app\napos-kiosk-watch.pyw")) { throw "Missing $app\napos-kiosk-watch.pyw after install." }
if (-not (Test-Path "$app\napos.cmd")) { throw "Missing $app\napos.cmd after install." }
Assert-UserPathCount 1 "after install"

# Work away from the checkout, with no other Python on PATH.
$work = Join-Path $env:TEMP "napos-check"
New-Item -ItemType Directory -Force -Path $work | Out-Null
Copy-Item "$PSScriptRoot\check_installed.py" $work
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot;$userPath"
Set-Location $work

$naposCmd = Get-Command napos -ErrorAction Stop
if ($naposCmd.Source -ne "$app\napos.cmd") {
    throw "Expected napos on PATH to resolve to $app\napos.cmd, got $($naposCmd.Source)."
}
$helpOut = (& napos --help) -join "`n"
if ($helpOut -notmatch "usage: napos" -or $helpOut -notmatch "--restore") {
    throw "napos --help did not print expected usage text."
}
$prevNativeErr = $PSNativeCommandUseErrorActionPreference
$PSNativeCommandUseErrorActionPreference = $false
try {
    $restoreOut = ("" | & napos --restore "$work\missing.db" --trial "$work\restore-check" 2>&1) -join "`n"
    $restoreExit = $LASTEXITCODE
}
finally {
    $PSNativeCommandUseErrorActionPreference = $prevNativeErr
}
if ($restoreExit -ne 1 -or $restoreOut -notmatch "Nothing was restored\.") {
    throw "napos --restore did not pass through console stdio and exit code (exit=$restoreExit)."
}
Write-Output "ok: napos.cmd works via user PATH"

$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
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
if ($shortcut.Arguments -notmatch [regex]::Escape("$app\napos-kiosk-watch.pyw")) {
    throw "The Startup shortcut does not invoke napos-kiosk-watch.pyw: $($shortcut.Arguments)"
}
$supervisor = Start-Process -FilePath $shortcut.TargetPath -ArgumentList $shortcut.Arguments -PassThru
$null = $supervisor.Handle  # for its exit code, as above
$till = $null
try {
    $first = Wait-ChildTillWindow -Supervisor $supervisor
    $till = $first.Process
    Write-Output "ok: the installed till opened its window"

    # With the till open, neither uninstalling nor setting up again may touch it.
    Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList $quiet
    if (-not (Test-Path "$app\unins000.exe") -or -not (Test-Path "$app\napos-runtime\Lib\os.py")) {
        throw "Uninstalling went ahead while the till was running."
    }
    $again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList $quiet
    if ($again.ExitCode -eq 0) { throw "Setup went ahead while the till was running." }
    $supervisor.Refresh()
    $till.Refresh()
    if ($supervisor.HasExited -or $till.HasExited) { throw "Setup or uninstalling closed the running till." }
    Write-Output "ok: a running till is left alone"

    # Force-killing the child till must cause the supervisor to restart it after the 3-second backoff.
    $firstPid = $till.Id
    Stop-Process -Id $firstPid -Force
    $till.WaitForExit()
    $killedAt = Get-Date
    $restarted = Wait-ChildTillWindow -Supervisor $supervisor -ExcludePid $firstPid
    $till = $restarted.Process
    if ($till.Id -eq $firstPid) { throw "Expected a new till process ID after crash restart." }
    $backoffSeconds = ($restarted.SpawnedAt - $killedAt).TotalSeconds
    if ($backoffSeconds -lt 2.5) {
        throw "The supervisor restarted the till after $([math]::Round($backoffSeconds, 2))s instead of the 3s backoff."
    }
    Write-Output "ok: the supervisor restarted the till after a crash"

    # Closing the till cleanly with exit code 0 must stop the supervisor without restarting.
    $null = $till.CloseMainWindow()
    if (-not $till.WaitForExit(15000)) { throw "The till did not exit cleanly after CloseMainWindow()." }
    $till.Refresh()
    if ($till.ExitCode -ne 0) { throw "The till exited with $($till.ExitCode) instead of 0 on clean close." }
    if (-not $supervisor.WaitForExit(10000)) { throw "The supervisor did not exit after a clean till exit." }
    $supervisor.Refresh()
    if ($supervisor.ExitCode -ne 0) { throw "The supervisor exited with $($supervisor.ExitCode) instead of 0." }
    Write-Output "ok: a clean till exit stopped the supervisor without restarting"
}
finally {
    if ($null -ne $supervisor -and -not $supervisor.HasExited) {
        Stop-Process -Id $supervisor.Id -Force
        $supervisor.WaitForExit()
    }
    if ($null -ne $till -and -not $till.HasExited) {
        Stop-Process -Id $till.Id -Force
        $till.WaitForExit()
    }
    if ($null -ne $supervisor) {
        foreach ($stray in @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($supervisor.Id)")) {
            Stop-Process -Id $stray.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
}
& $python -I "$work\check_installed.py" $app till $data

# Setting up again with the kiosk box unticked removes the Startup shortcut.
$again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/MERGETASKS=!kiosk")
if ($again.ExitCode -ne 0) { throw "Setting up again exited with $($again.ExitCode)." }
if (Test-Path $startup) { throw "Setting up again without the kiosk task left the Startup shortcut." }
Assert-UserPathCount 1 "after repeat install without kiosk"
# Put it back, so that uninstalling is seen to remove it.
$again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/TASKS=kiosk")
if ($again.ExitCode -ne 0) { throw "Setting up again with kiosk exited with $($again.ExitCode)." }
if (-not (Test-Path $startup)) { throw "Ticking the kiosk task again made no Startup shortcut." }
Assert-UserPathCount 1 "after repeat install with kiosk"

# Uninstalling must leave the till's data alone. The uninstaller hands over to a copy of
# itself, so wait for that copy too.
Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList $quiet
if (Test-Path "$app\napos-runtime") { throw "Uninstalling left the program behind." }
if (Test-Path "$app\napos-kiosk-watch.pyw") { throw "Uninstalling left napos-kiosk-watch.pyw behind." }
if (Test-Path "$app\napos.cmd") { throw "Uninstalling left napos.cmd behind." }
if (-not (Test-Path "$data\till.db")) { throw "Uninstalling removed the till's data." }
if (Test-Path $startup) { throw "Uninstalling left the Startup shortcut." }
if (Test-Path $menu) { throw "Uninstalling left the Start menu shortcut." }
Assert-UserPathCount 0 "after uninstall"
Write-Output "ok: Windows installer verified"

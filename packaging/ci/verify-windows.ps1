#Requires -Version 7.4
# Install the built Windows installer for this account and verify the installed till.
#   verify-windows.ps1 -Installer path\to\setup.exe
# For a throwaway machine such as a CI runner: it uninstalls at the end.
param(
    [string]$Installer = "",
    [string]$LogDir = ""
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

$app = if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    Join-Path $env:LOCALAPPDATA "Programs\Not Another POS"
}
else {
    ""
}
$data = if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    Join-Path $env:LOCALAPPDATA "napos\till"
}
else {
    ""
}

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

function Write-DiagnosticLine {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Message
    )
    Write-Information -MessageData $Message -InformationAction Continue
}

function Write-InnoLog {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Context,
        [int]$TailLines = 200
    )
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
            Write-DiagnosticLine "diag: Inno Setup log not found for ${Context}: $Path"
            return
        }
        $item = Get-Item -LiteralPath $Path -ErrorAction Stop
        Write-DiagnosticLine "diag: Inno Setup log for $Context ($($item.FullName), $($item.Length) bytes):"
        Get-Content -LiteralPath $Path -Tail $TailLines -ErrorAction Stop | ForEach-Object {
            Write-DiagnosticLine "  $_"
        }
    }
    catch {
        Write-Warning "diag: failed to read Inno Setup log ${Path}: $($_.Exception.Message)"
    }
}

function Write-SetupRefusalDiagnostic {
    param(
        [Parameter(Mandatory = $true)][string]$Reason,
        [string[]]$WaitPaths = @(),
        [string]$LogPath = "",
        [string]$AppDir = $app,
        [string]$DataDir = $data
    )
    Write-DiagnosticLine "diag: setup refusal: $Reason"
    $existingPaths = @()
    foreach ($item in $WaitPaths) {
        if (-not (Test-Path -LiteralPath $item -PathType Leaf)) {
            Write-DiagnosticLine "diag: file lock probe: $item -> missing"
            continue
        }
        $existingPaths += $item
        $stream = $null
        try {
            $stream = [System.IO.File]::Open(
                $item,
                [System.IO.FileMode]::Open,
                [System.IO.FileAccess]::ReadWrite,
                [System.IO.FileShare]::ReadWrite
            )
            Write-DiagnosticLine "diag: file lock probe: $item -> unlocked"
        }
        catch {
            Write-DiagnosticLine "diag: file lock probe: $item -> locked ($($_.Exception.GetType().Name): $($_.Exception.Message))"
        }
        finally {
            if ($null -ne $stream) {
                $stream.Dispose()
            }
        }
    }

    if ($existingPaths.Count -gt 0) {
        try {
            if (-not ([System.Management.Automation.PSTypeName]"NaposFileLockProbe").Type) {
                Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

public static class NaposFileLockProbe
{
    private const int RmRebootReasonNone = 0;
    private const int CCH_RM_MAX_APP_NAME = 255;
    private const int CCH_RM_MAX_SVC_NAME = 63;
    private const int ERROR_MORE_DATA = 234;

    [StructLayout(LayoutKind.Sequential)]
    private struct RM_UNIQUE_PROCESS
    {
        public int dwProcessId;
        public FILETIME ProcessStartTime;
    }

    private enum RM_APP_TYPE
    {
        RmUnknownApp = 0,
        RmMainWindow = 1,
        RmOtherWindow = 2,
        RmService = 3,
        RmExplorer = 4,
        RmConsole = 5,
        RmCritical = 1000
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct RM_PROCESS_INFO
    {
        public RM_UNIQUE_PROCESS Process;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = CCH_RM_MAX_APP_NAME + 1)]
        public string strAppName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = CCH_RM_MAX_SVC_NAME + 1)]
        public string strServiceShortName;
        public RM_APP_TYPE ApplicationType;
        public uint AppStatus;
        public uint TSSessionId;
        [MarshalAs(UnmanagedType.Bool)]
        public bool bRestartable;
    }

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmStartSession(out uint pSessionHandle, int dwSessionFlags, StringBuilder strSessionKey);

    [DllImport("rstrtmgr.dll")]
    private static extern int RmEndSession(uint pSessionHandle);

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmRegisterResources(
        uint pSessionHandle,
        uint nFiles,
        string[] rgsFilenames,
        uint nApplications,
        IntPtr rgApplications,
        uint nServices,
        string[] rgsServiceNames);

    [DllImport("rstrtmgr.dll")]
    private static extern int RmGetList(
        uint dwSessionHandle,
        out uint pnProcInfoNeeded,
        ref uint pnProcInfo,
        [In, Out] RM_PROCESS_INFO[] rgAffectedApps,
        ref uint lpdwRebootReasons);

    public static string[] GetLockingProcesses(string[] paths)
    {
        var results = new List<string>();
        if (paths == null || paths.Length == 0)
        {
            return results.ToArray();
        }

        uint handle = 0;
        var key = new StringBuilder(64);
        int res = RmStartSession(out handle, 0, key);
        if (res != 0)
        {
            results.Add("RmStartSession failed with code " + res);
            return results.ToArray();
        }

        try
        {
            res = RmRegisterResources(handle, (uint)paths.Length, paths, 0, IntPtr.Zero, 0, null);
            if (res != 0)
            {
                results.Add("RmRegisterResources failed with code " + res);
                return results.ToArray();
            }

            uint pnProcInfoNeeded = 0;
            uint pnProcInfo = 0;
            uint lpdwRebootReasons = RmRebootReasonNone;
            res = RmGetList(handle, out pnProcInfoNeeded, ref pnProcInfo, null, ref lpdwRebootReasons);
            if (res == ERROR_MORE_DATA && pnProcInfoNeeded > 0)
            {
                var processInfo = new RM_PROCESS_INFO[pnProcInfoNeeded];
                pnProcInfo = pnProcInfoNeeded;
                res = RmGetList(handle, out pnProcInfoNeeded, ref pnProcInfo, processInfo, ref lpdwRebootReasons);
                if (res == 0)
                {
                    for (int i = 0; i < pnProcInfo; i++)
                    {
                        var info = processInfo[i];
                        results.Add(
                            "pid=" + info.Process.dwProcessId +
                            " app=" + info.strAppName +
                            " svc=" + info.strServiceShortName +
                            " type=" + info.ApplicationType);
                    }
                }
                else
                {
                    results.Add("RmGetList(2) failed with code " + res);
                }
            }
            else if (res != 0)
            {
                results.Add("RmGetList(1) failed with code " + res);
            }
        }
        finally
        {
            RmEndSession(handle);
        }

        return results.ToArray();
    }
}
'@
            }
            $holders = @([NaposFileLockProbe]::GetLockingProcesses([string[]]$existingPaths))
            if ($holders.Count -eq 0) {
                Write-DiagnosticLine "diag: Restart Manager holders: none"
            }
            else {
                foreach ($holder in $holders) {
                    Write-DiagnosticLine "diag: Restart Manager holder: $holder"
                }
            }
        }
        catch {
            Write-Warning "diag: Restart Manager lookup failed: $($_.Exception.Message)"
        }
    }

    try {
        $pathPatterns = @("napos", "not-another-pos")
        if (-not [string]::IsNullOrWhiteSpace($AppDir)) {
            $pathPatterns += [regex]::Escape($AppDir)
        }
        if (-not [string]::IsNullOrWhiteSpace($DataDir)) {
            $pathPatterns += [regex]::Escape($DataDir)
        }
        $pathRegex = "(" + ($pathPatterns -join "|") + ")"
        $relevant = @(
            Get-CimInstance -ClassName Win32_Process |
                Where-Object {
                    $_.Name -match '^(pythonw?|napos|unins000|not-another-pos|MsMpEng|WerFault)' -or
                    (-not [string]::IsNullOrWhiteSpace($_.ExecutablePath) -and $_.ExecutablePath -match $pathRegex) -or
                    (-not [string]::IsNullOrWhiteSpace($_.CommandLine) -and $_.CommandLine -match $pathRegex)
                }
        )
        if ($relevant.Count -eq 0) {
            Write-DiagnosticLine "diag: relevant running processes: none"
        }
        else {
            foreach ($procItem in $relevant) {
                Write-DiagnosticLine "diag: proc pid=$($procItem.ProcessId) ppid=$($procItem.ParentProcessId) name=$($procItem.Name) exe=$($procItem.ExecutablePath) cmd=$($procItem.CommandLine)"
            }
        }
    }
    catch {
        Write-Warning "diag: failed to enumerate running processes: $($_.Exception.Message)"
    }

    if (-not [string]::IsNullOrWhiteSpace($LogPath)) {
        Write-InnoLog -Path $LogPath -Context $Reason
    }
}

function Wait-FileUnlocked {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$Path,
        [int]$TimeoutSeconds = 30
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ($true) {
        $locked = @()
        foreach ($item in $Path) {
            if (-not (Test-Path -LiteralPath $item -PathType Leaf)) {
                continue
            }
            $stream = $null
            try {
                # Match Inno Setup's FileInUse check (fmOpenReadWrite or fmShareDenyNone).
                $stream = [System.IO.File]::Open(
                    $item,
                    [System.IO.FileMode]::Open,
                    [System.IO.FileAccess]::ReadWrite,
                    [System.IO.FileShare]::ReadWrite
                )
            }
            catch [System.IO.IOException] {
                $locked += $item
            }
            catch [System.UnauthorizedAccessException] {
                $locked += $item
            }
            finally {
                if ($null -ne $stream) {
                    $stream.Dispose()
                }
            }
        }
        if ($locked.Count -eq 0) {
            return
        }
        if ((Get-Date) -ge $deadline) {
            $message = "Timed out after ${TimeoutSeconds}s waiting for file lock release on: $($locked -join ', ')."
            Write-SetupRefusalDiagnostic -Reason $message -WaitPaths $Path
            throw $message
        }
        Start-Sleep -Milliseconds 250
    }
}

function Get-ActiveTillProcess {
    param(
        [string]$AppDir = $app,
        [scriptblock]$ProcessEnumerator = $null
    )
    $processes = if ($null -ne $ProcessEnumerator) {
        @(& $ProcessEnumerator)
    }
    else {
        @(Get-CimInstance -ClassName Win32_Process)
    }
    $normalizedApp = if (-not [string]::IsNullOrWhiteSpace($AppDir)) {
        $AppDir.TrimEnd('\', '/')
    }
    else {
        ""
    }
    $appPrefixPattern = if ($normalizedApp -ne "") {
        '^' + [regex]::Escape($normalizedApp) + '([\\/]|$)'
    }
    else {
        ""
    }
    $appAnyPattern = if ($normalizedApp -ne "") {
        [regex]::Escape($normalizedApp)
    }
    else {
        ""
    }

    $active = @()
    foreach ($procItem in $processes) {
        if ($null -eq $procItem) {
            continue
        }
        $name = [string]$procItem.Name
        $exe = [string]$procItem.ExecutablePath
        $cmd = [string]$procItem.CommandLine
        $isNaposExe = $name -match '^napos(\.exe)?$'
        $isSupervisorCmd = (-not [string]::IsNullOrWhiteSpace($cmd)) -and ($cmd -match 'napos-kiosk-watch\.pyw')
        $isPython = $name -match '^pythonw?(\.exe)?$'
        $isPythonFromApp = $isPython -and $appPrefixPattern -ne "" -and (
            (-not [string]::IsNullOrWhiteSpace($exe) -and $exe -match $appPrefixPattern) -or
            (-not [string]::IsNullOrWhiteSpace($cmd) -and $cmd -match $appAnyPattern)
        )
        $isPythonTillCmd = $isPython -and (-not [string]::IsNullOrWhiteSpace($cmd)) -and ($cmd -match '(^|\s)-m\s+napos(\s|$)')
        if ($isNaposExe -or $isSupervisorCmd -or $isPythonFromApp -or $isPythonTillCmd) {
            $active += $procItem
        }
    }
    return $active
}

function Test-CanRetrySetupExit7 {
    param(
        [Parameter(Mandatory = $true)][int]$ExitCode,
        [Parameter(Mandatory = $true)][int]$Attempt,
        [Parameter(Mandatory = $true)][int]$MaxAttempts,
        [string]$AppDir = $app,
        [string]$LogPath = "",
        [scriptblock]$ActiveTillCheck = $null
    )
    if ($ExitCode -ne 7) {
        return [pscustomobject]@{
            CanRetry        = $false
            ActiveProcesses = @()
            Reason          = "Exit code $ExitCode is not eligible for retry (only exit code 7 may be retried)."
        }
    }
    if ($Attempt -ge $MaxAttempts) {
        return [pscustomobject]@{
            CanRetry        = $false
            ActiveProcesses = @()
            Reason          = "Attempt $Attempt reached maximum allowed attempts ($MaxAttempts)."
        }
    }

    $activeProcesses = @()
    try {
        if ($null -ne $ActiveTillCheck) {
            $activeProcesses = @(& $ActiveTillCheck)
        }
        else {
            $activeProcesses = @(Get-ActiveTillProcess -AppDir $AppDir)
        }
    }
    catch {
        return [pscustomobject]@{
            CanRetry        = $false
            ActiveProcesses = @()
            Reason          = "Cannot verify absence of active till/supervisor processes: $($_.Exception.Message)"
        }
    }

    if ($activeProcesses.Count -gt 0) {
        $summary = @(
            $activeProcesses | ForEach-Object {
                if ($null -ne $_.ProcessId -or $null -ne $_.Name) {
                    "pid=$($_.ProcessId) name=$($_.Name)"
                }
                else {
                    [string]$_
                }
            }
        ) -join ", "
        return [pscustomobject]@{
            CanRetry        = $false
            ActiveProcesses = $activeProcesses
            Reason          = "Active till or supervisor process detected ($summary); refusing to retry exit code 7."
        }
    }

    $logNote = "no active till or supervisor process detected"
    if (-not [string]::IsNullOrWhiteSpace($LogPath) -and (Test-Path -LiteralPath $LogPath -PathType Leaf)) {
        try {
            $logContent = Get-Content -LiteralPath $LogPath -Raw -ErrorAction Stop
            if ($logContent -match 'Not Another POS is running|PrepareToInstall') {
                $logNote = "Inno Setup PrepareToInstall refusal with no active till or supervisor process detected"
            }
        }
        catch {
            Write-Warning "diag: failed to inspect Inno Setup log ${LogPath} for retry check: $($_.Exception.Message)"
        }
    }

    return [pscustomobject]@{
        CanRetry        = $true
        ActiveProcesses = @()
        Reason          = "Exit code 7 on attempt $Attempt/$MaxAttempts is eligible for one bounded retry ($logNote)."
    }
}

function Invoke-SetupWithRetry {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$WaitPaths,
        [Parameter(Mandatory = $true)][string]$Context,
        [Parameter(Mandatory = $true)][string]$LogDir,
        [Parameter(Mandatory = $true)][string]$LogPrefix,
        [int]$MaxAttempts = 2,
        [int]$RetryDelaySeconds = 2,
        [string]$AppDir = $app,
        [string]$DataDir = $data,
        [scriptblock]$StartSetup = $null,
        [scriptblock]$WaitUnlock = $null,
        [scriptblock]$ActiveTillCheck = $null
    )
    if ($MaxAttempts -lt 1) {
        throw "MaxAttempts must be at least 1, got $MaxAttempts."
    }
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        if ($null -ne $WaitUnlock) {
            & $WaitUnlock $WaitPaths
        }
        else {
            Wait-FileUnlocked -Path $WaitPaths
        }
        $logPath = Join-Path $LogDir "$LogPrefix-attempt-$attempt.log"
        $attemptArgs = @($ArgumentList) + "/LOG=`"$logPath`""
        $proc = if ($null -ne $StartSetup) {
            & $StartSetup $FilePath $attemptArgs $logPath $attempt
        }
        else {
            Start-Process -FilePath $FilePath -Wait -PassThru -ArgumentList $attemptArgs
        }
        if ($proc.ExitCode -eq 0) {
            return
        }
        Write-SetupRefusalDiagnostic -Reason "$Context exited with $($proc.ExitCode) (attempt $attempt/$MaxAttempts)" -WaitPaths $WaitPaths -LogPath $logPath -AppDir $AppDir -DataDir $DataDir
        $retryDecision = Test-CanRetrySetupExit7 -ExitCode $proc.ExitCode -Attempt $attempt -MaxAttempts $MaxAttempts -AppDir $AppDir -LogPath $logPath -ActiveTillCheck $ActiveTillCheck
        Write-DiagnosticLine "diag: retry decision: $($retryDecision.Reason)"
        if ($retryDecision.CanRetry) {
            Write-Warning "$Context exited with 7 (attempt $attempt/$MaxAttempts; log: $logPath); no active till or supervisor process detected, waiting for file locks to clear before retrying."
            if ($RetryDelaySeconds -gt 0) {
                Start-Sleep -Seconds $RetryDelaySeconds
            }
            continue
        }
        throw "$Context exited with $($proc.ExitCode) (attempt $attempt/$MaxAttempts; $($retryDecision.Reason); log: $logPath)."
    }
}

function Write-TillDiagnostic {
    param(
        [Parameter(Mandatory = $true)][string]$Reason,
        [System.Diagnostics.Process]$Supervisor = $null,
        [System.Diagnostics.Process]$Child = $null,
        [string]$DataDir = $data
    )
    Write-DiagnosticLine "diag: $Reason"
    $processEntries = @(
        @{ Label = "supervisor"; Process = $Supervisor },
        @{ Label = "till"; Process = $Child }
    )
    foreach ($entry in $processEntries) {
        $label = $entry.Label
        $proc = $entry.Process
        if ($null -eq $proc) {
            Write-DiagnosticLine "diag: $label process: <none>"
            continue
        }
        try {
            $proc.Refresh()
            $state = if ($proc.HasExited) { "exited($($proc.ExitCode))" } else { "running" }
            $cpu = try {
                $proc.TotalProcessorTime.ToString()
            }
            catch {
                "unavailable ($($_.Exception.Message))"
            }
            Write-DiagnosticLine "diag: $label process pid=$($proc.Id) state=$state title='$($proc.MainWindowTitle)' hwnd=$($proc.MainWindowHandle) cpu=$cpu"
        }
        catch {
            Write-Warning "diag: failed to inspect $label process: $($_.Exception.Message)"
        }
    }
    if ($null -ne $Supervisor) {
        try {
            $children = @(Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId = $($Supervisor.Id)")
            if ($children.Count -eq 0) {
                Write-DiagnosticLine "diag: supervisor child processes: none"
            }
            else {
                foreach ($item in $children) {
                    Write-DiagnosticLine "diag: supervisor child pid=$($item.ProcessId) name=$($item.Name) cmd=$($item.CommandLine)"
                }
            }
        }
        catch {
            Write-Warning "diag: failed to list supervisor child processes: $($_.Exception.Message)"
        }
    }
    try {
        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes
        foreach ($entry in $processEntries) {
            $label = $entry.Label
            $proc = $entry.Process
            if ($null -eq $proc) {
                continue
            }
            try {
                $proc.Refresh()
                if ($proc.HasExited -or $proc.MainWindowHandle -eq [IntPtr]::Zero) {
                    continue
                }
                $root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
                if ($null -eq $root) {
                    continue
                }
                $texts = @()
                if (-not [string]::IsNullOrWhiteSpace($root.Current.Name)) {
                    $texts += $root.Current.Name.Trim()
                }
                $descendants = $root.FindAll(
                    [System.Windows.Automation.TreeScope]::Descendants,
                    [System.Windows.Automation.Condition]::TrueCondition
                )
                foreach ($element in $descendants) {
                    $name = $element.Current.Name
                    if (-not [string]::IsNullOrWhiteSpace($name)) {
                        $texts += $name.Trim()
                    }
                }
                $uniqueTexts = @($texts | Select-Object -Unique)
                if ($uniqueTexts.Count -gt 0) {
                    Write-DiagnosticLine "diag: $label dialog text: $($uniqueTexts -join ' | ')"
                }
            }
            catch {
                Write-Warning "diag: failed to read UI Automation text for ${label}: $($_.Exception.Message)"
            }
        }
    }
    catch {
        Write-Warning "diag: UI Automation unavailable: $($_.Exception.Message)"
    }
    $logDirs = @(
        (Join-Path $DataDir "logs"),
        (Join-Path $env:LOCALAPPDATA "napos\logs")
    ) | Select-Object -Unique
    foreach ($dir in $logDirs) {
        try {
            if (-not (Test-Path -LiteralPath $dir -PathType Container)) {
                Write-DiagnosticLine "diag: log directory not found: $dir"
                continue
            }
            $logFiles = @(Get-ChildItem -LiteralPath $dir -File -ErrorAction Stop | Sort-Object -Property LastWriteTime -Descending)
            if ($logFiles.Count -eq 0) {
                Write-DiagnosticLine "diag: log directory is empty: $dir"
                continue
            }
            foreach ($file in $logFiles) {
                Write-DiagnosticLine "diag: tail of $($file.FullName) ($($file.Length) bytes):"
                try {
                    Get-Content -LiteralPath $file.FullName -Tail 80 -ErrorAction Stop | ForEach-Object {
                        Write-DiagnosticLine "  $_"
                    }
                }
                catch {
                    Write-Warning "diag: failed to read log file $($file.FullName): $($_.Exception.Message)"
                }
            }
        }
        catch {
            Write-Warning "diag: failed to inspect log directory ${dir}: $($_.Exception.Message)"
        }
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
            $message = "The kiosk supervisor exited with $($Supervisor.ExitCode) before starting the till."
            Write-TillDiagnostic -Reason $message -Supervisor $Supervisor -Child $child
            throw $message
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
            $message = "The kiosk supervisor did not start a till process within 30 seconds."
            Write-TillDiagnostic -Reason $message -Supervisor $Supervisor -Child $child
            throw $message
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
            $message = "The kiosk supervisor exited with $($Supervisor.ExitCode) before the till opened its window."
            Write-TillDiagnostic -Reason $message -Supervisor $Supervisor -Child $child
            throw $message
        }
        $child.Refresh()
        if ($child.HasExited) {
            $message = "The till exited with $($child.ExitCode) before opening its window."
            Write-TillDiagnostic -Reason $message -Supervisor $Supervisor -Child $child
            throw $message
        }
        if ($child.MainWindowTitle -eq "Not Another POS (trial)") {
            return [pscustomobject]@{ Process = $child; SpawnedAt = $spawnedAt }
        }
        if ($child.MainWindowTitle -eq "Not Another POS") {
            $message = "The till showed an error dialog."
            Write-TillDiagnostic -Reason $message -Supervisor $Supervisor -Child $child
            throw $message
        }
        $now = $child.TotalProcessorTime
        if ($now -eq $used) {
            $message = "The till stopped working without opening its window."
            Write-TillDiagnostic -Reason $message -Supervisor $Supervisor -Child $child
            throw $message
        }
        $used = $now
        # Ten seconds: several times the whole start of the installed screens, measured at
        # about 2 s offscreen on Linux, so a till still loading has always used more CPU time.
        Start-Sleep -Seconds 10
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    if ([string]::IsNullOrWhiteSpace($Installer)) {
        throw "The -Installer parameter is required."
    }
    if (Test-Path $data) { throw "$data already exists. This check is for a clean machine." }

    $setupLogDir = if (-not [string]::IsNullOrWhiteSpace($LogDir)) {
        $LogDir
    }
    elseif (-not [string]::IsNullOrWhiteSpace($env:RUNNER_TEMP)) {
        Join-Path $env:RUNNER_TEMP "napos-setup-logs"
    }
    else {
        Join-Path $env:TEMP "napos-setup-logs"
    }
    New-Item -ItemType Directory -Force -Path $setupLogDir | Out-Null

    $setupFile = (Resolve-Path $Installer).Path
    $quiet = "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"
    $initialSetupLog = Join-Path $setupLogDir "setup-initial.log"
    $setup = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/TASKS=kiosk" + "/LOG=`"$initialSetupLog`"")
    if ($setup.ExitCode -ne 0) {
        Write-InnoLog -Path $initialSetupLog -Context "Initial setup"
        throw "The installer exited with $($setup.ExitCode) (log: $initialSetupLog)."
    }

    if (-not (Test-Path "$app\napos-kiosk-watch.pyw")) { throw "Missing $app\napos-kiosk-watch.pyw after install." }
    if (-not (Test-Path "$app\napos.cmd")) { throw "Missing $app\napos.cmd after install." }
    if (-not (Test-Path "$app\LICENSE")) { throw "Missing $app\LICENSE after install." }
    if (-not (Test-Path "$app\CHANGE_DATES.md")) { throw "Missing $app\CHANGE_DATES.md after install." }
    $licenseContent = Get-Content -LiteralPath "$app\LICENSE" -Raw
    if ($licenseContent -notmatch "Business Source License 1\.1" -or $licenseContent -notmatch "Matt Millar, carrying on business as Matt Millar Technology Solutions") {
        throw "Installed $app\LICENSE does not contain expected BUSL-1.1 terms and Licensor."
    }
    if (-not (Test-Path "$app\SBOM.json")) { throw "Missing $app\SBOM.json after install." }
    if (-not (Test-Path "$app\THIRD_PARTY_NOTICES.txt")) { throw "Missing $app\THIRD_PARTY_NOTICES.txt after install." }
    if (-not (Test-Path "$app\THIRD_PARTY_COMPLIANCE.md")) { throw "Missing $app\THIRD_PARTY_COMPLIANCE.md after install." }
    foreach ($licName in @(
        "GPL-3.0-only.txt",
        "LGPL-3.0-only.txt",
        "Apache-2.0.txt",
        "BSD-3-Clause-pyserial.txt",
        "BSD-3-Clause-SQLCipher.txt"
    )) {
        if (-not (Test-Path "$app\licenses\$licName")) {
            throw "Missing $app\licenses\$licName after install."
        }
    }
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

    # Clear any external Qt overrides so verification cannot fall back to system-provided Qt.
    foreach ($qtVar in @(
        "QT_PLUGIN_PATH",
        "QML_IMPORT_PATH",
        "QML2_IMPORT_PATH",
        "QT_QPA_PLATFORM_PLUGIN_PATH",
        "QT_QPA_PLATFORMTHEME",
        "QT_STYLE_OVERRIDE",
        "QT_IM_MODULE",
        "QT_LOGGING_RULES",
        "QML_DISK_CACHE_PATH",
        "QML_DISABLE_DISK_CACHE",
        "QML_IMPORT_TRACE",
        "QT_DEBUG_PLUGINS"
    )) {
        Remove-Item "Env:$qtVar" -ErrorAction SilentlyContinue
    }

    $env:QT_QPA_PLATFORM = "offscreen"
    $env:QT_QUICK_BACKEND = "software"
    & $python -I "$work\check_installed.py" $app driver
    Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue

    # Traced QML import + Qt plugin qualification under normal and cold/cache-disabled QML
    # for both offscreen (qoffscreen.dll) and the real Windows platform plugin (qwindows.dll).
    & $python -I "$work\check_installed.py" $app trace-verify --backend offscreen --cache-mode normal --expected-plugin qoffscreen.dll
    & $python -I "$work\check_installed.py" $app trace-verify --backend offscreen --cache-mode cold --expected-plugin qoffscreen.dll
    & $python -I "$work\check_installed.py" $app trace-verify --backend windows --cache-mode normal --expected-plugin qwindows.dll
    & $python -I "$work\check_installed.py" $app trace-verify --backend windows --cache-mode cold --expected-plugin qwindows.dll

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
        $runningUninsLog = Join-Path $setupLogDir "unins-while-running.log"
        Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList ($quiet + "/LOG=`"$runningUninsLog`"")
        if (-not (Test-Path "$app\unins000.exe") -or -not (Test-Path "$app\napos-runtime\Lib\os.py")) {
            Write-InnoLog -Path $runningUninsLog -Context "Uninstall while till running"
            throw "Uninstalling went ahead while the till was running."
        }
        $runningSetupLog = Join-Path $setupLogDir "setup-while-running.log"
        $again = Start-Process -FilePath $setupFile -Wait -PassThru -ArgumentList ($quiet + "/LOG=`"$runningSetupLog`"")
        if ($again.ExitCode -eq 0) {
            Write-InnoLog -Path $runningSetupLog -Context "Setup while till running"
            throw "Setup went ahead while the till was running."
        }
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

    $runtimeBinaries = @(
        "$app\napos-runtime\python.exe",
        "$app\napos-runtime\pythonw.exe"
    )

    # Setting up again with the kiosk box unticked removes the Startup shortcut.
    Invoke-SetupWithRetry -FilePath $setupFile -ArgumentList ($quiet + "/MERGETASKS=!kiosk") -WaitPaths $runtimeBinaries -Context "Setting up again" -LogDir $setupLogDir -LogPrefix "setup-repeat-no-kiosk"
    if (Test-Path $startup) { throw "Setting up again without the kiosk task left the Startup shortcut." }
    Assert-UserPathCount 1 "after repeat install without kiosk"
    # Put it back, so that uninstalling is seen to remove it.
    Invoke-SetupWithRetry -FilePath $setupFile -ArgumentList ($quiet + "/TASKS=kiosk") -WaitPaths $runtimeBinaries -Context "Setting up again with kiosk" -LogDir $setupLogDir -LogPrefix "setup-repeat-kiosk"
    if (-not (Test-Path $startup)) { throw "Ticking the kiosk task again made no Startup shortcut." }
    Assert-UserPathCount 1 "after repeat install with kiosk"

    # Uninstalling must leave the till's data alone. The uninstaller hands over to a copy of
    # itself, so wait for that copy too.
    Wait-FileUnlocked -Path $runtimeBinaries
    $finalUninsLog = Join-Path $setupLogDir "unins-final.log"
    Start-Process -FilePath "$app\unins000.exe" -Wait -ArgumentList ($quiet + "/LOG=`"$finalUninsLog`"")
    if (Test-Path "$app\napos-runtime") { throw "Uninstalling left the program behind." }
    if (Test-Path "$app\napos-kiosk-watch.pyw") { throw "Uninstalling left napos-kiosk-watch.pyw behind." }
    if (Test-Path "$app\napos.cmd") { throw "Uninstalling left napos.cmd behind." }
    if (Test-Path "$app\LICENSE") { throw "Uninstalling left LICENSE behind." }
    if (Test-Path "$app\CHANGE_DATES.md") { throw "Uninstalling left CHANGE_DATES.md behind." }
    if (Test-Path "$app\SBOM.json") { throw "Uninstalling left SBOM.json behind." }
    if (Test-Path "$app\THIRD_PARTY_NOTICES.txt") { throw "Uninstalling left THIRD_PARTY_NOTICES.txt behind." }
    if (Test-Path "$app\THIRD_PARTY_COMPLIANCE.md") { throw "Uninstalling left THIRD_PARTY_COMPLIANCE.md behind." }
    if (Test-Path "$app\licenses") { throw "Uninstalling left licenses directory behind." }
    if (-not (Test-Path "$data\till.db")) { throw "Uninstalling removed the till's data." }
    if (Test-Path $startup) { throw "Uninstalling left the Startup shortcut." }
    if (Test-Path $menu) { throw "Uninstalling left the Start menu shortcut." }
    Assert-UserPathCount 0 "after uninstall"
    Write-Output "ok: Windows installer verified"
}

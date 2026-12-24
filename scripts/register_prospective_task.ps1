<#
.SYNOPSIS
  Deploy the ingestor runtime and register the daily Prospective Vault task (run as Administrator).
.DESCRIPTION
  The task runs as the Zone B account, which cannot read the developer's profile: neither the
  repository, nor uv, nor the per-user Python. The script therefore
    1. deploys src, policies, a private Python and the locked dependencies to a new directory
       below Program Files, and verifies that only administrators can write or replace it,
    2. grants the account the "Log on as a batch job" right,
    3. runs it once through a separate one-off task, into a first-run-* directory of the vault
       that the daily task never uses, and requires exit code 0,
    4. only then replaces the daily task, starts it for yesterday's data and checks the result.
  A failure before step 4 leaves the existing daily task untouched; a failure in step 4 restores
  it (or removes the new task if there was none).
  Deployments and first-run directories are never deleted once a run has used them.
  Rerun it after every change to the ingestor: the task never reads the repository.
  -DryRun prints the task definition and changes nothing.
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = "",
    [string]$UvPath = "uv",
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $RepoRoot = Split-Path -Parent $ScriptDir
}

# Fixed, as in policies/zones.yaml and policies/prospective_vault.yaml.
$TaskName = "QuantResearchOS_ProspectiveVault_Daily"
$Account = "quant_eval"
$VaultRoot = "G:\QuantResearch_ZoneB_Vault"

# Far longer than a run needs: one day is six requests, each with 15 s to connect and to answer.
$FirstRunTimeoutSec = 900

$PythonVersion = "3.12"
# Not a parameter, and asked from Windows rather than from the environment.
$ProgramFiles = [Environment]::GetFolderPath("ProgramFiles")
$DeployRoot = Join-Path $ProgramFiles "QuantResearchOS"
$RuntimeRoot = Join-Path $DeployRoot ("runtime-" + [DateTime]::UtcNow.ToString("yyyyMMddHHmmss") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
$AppRoot = Join-Path $RuntimeRoot "app"
$PythonExe = Join-Path $RuntimeRoot "venv\Scripts\python.exe"

# Derive local trigger time from 00:15 UTC (09:15 KST on UTC+9 hosts).
$TriggerDateTimeLocal = [DateTime]::SpecifyKind([DateTime]::UtcNow.Date.AddMinutes(15), 'Utc').ToLocalTime()
$TriggerTimeLocal = $TriggerDateTimeLocal.ToString("HH:mm")
# No cmd.exe wrapper: the paths reach CreateProcess without another round of expansion.
$CommandArgs = "-B -X utf8 -m evaluation.prospective.binance_ingestor --date yesterday"

function Invoke-Native {
    param([string]$Exe, [string[]]$NativeArgs, [int]$MaxOkExit = 0)
    # Native stderr (uv progress) must not become a terminating error under PS 5.1.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Exe @NativeArgs | Out-Host } finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -lt 0 -or $LASTEXITCODE -gt $MaxOkExit) { throw "$Exe $($NativeArgs -join ' ') failed with exit code $LASTEXITCODE" }
}

function Assert-PlainPath {
    param([string]$Path)
    # Every existing component, from the drive down, before anything is created below it.
    $current = [IO.Path]::GetFullPath($Path)
    while ($current) {
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($null -ne $item -and (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint))) {
            throw "refusing to deploy through a file, junction or symbolic link: $current"
        }
        $current = [IO.Path]::GetDirectoryName($current)
    }
}

function Assert-AdminOnly {
    param([string]$Path, [switch]$Recurse)
    # SYSTEM, Administrators, TrustedInstaller
    $trusted = @("S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")
    # Write, append, delete, change permissions, take ownership, GENERIC_WRITE and GENERIC_ALL.
    $writeMask = 0x500D0156
    $sidType = [System.Security.Principal.SecurityIdentifier]
    $items = @(Get-Item -LiteralPath $Path -Force)
    if ($Recurse) { $items += @(Get-ChildItem -LiteralPath $Path -Recurse -Force) }
    foreach ($item in $items) {
        $acl = $item.GetAccessControl()
        $owner = $acl.GetOwner($sidType).Value
        if ($owner -notin $trusted) { throw "$($item.FullName) is owned by $owner, not by an administrator" }
        foreach ($rule in $acl.GetAccessRules($true, $true, $sidType)) {
            if ($rule.AccessControlType -eq "Allow" -and
                -not ($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) -and
                ([int]$rule.FileSystemRights -band $writeMask) -and
                $rule.IdentityReference.Value -notin $trusted) {
                throw "$($item.FullName) is writable by $($rule.IdentityReference.Value)"
            }
        }
    }
}

function Initialize-DeployRoot {
    Assert-PlainPath -Path $DeployRoot
    Assert-AdminOnly -Path $ProgramFiles
    if (-not (Test-Path -LiteralPath $DeployRoot)) { New-Item -ItemType Directory -Path $DeployRoot | Out-Null }
    # Owner Administrators; full control for SYSTEM and Administrators; read for Users. Not
    # inherited, so Program Files' CREATOR OWNER entry gives nobody rights to what they copy in.
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm("O:BAG:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)")
    [IO.Directory]::SetAccessControl($DeployRoot, $acl)
    Assert-PlainPath -Path $DeployRoot
    Assert-AdminOnly -Path $DeployRoot
}

function Install-Runtime {
    param([string]$Uv)
    New-Item -ItemType Directory -Path $AppRoot | Out-Null
    foreach ($tree in @("src", "policies")) {
        # robocopy exit codes below 8 mean success.
        Invoke-Native "robocopy" @((Join-Path $RepoRoot $tree), (Join-Path $AppRoot $tree),
            "/E", "/XJ", "/XD", "__pycache__", "/NFL", "/NDL", "/NJH", "/NJS", "/NP") -MaxOkExit 7
    }
    foreach ($file in @("pyproject.toml", "uv.lock")) {
        Copy-Item -LiteralPath (Join-Path $RepoRoot $file) -Destination $AppRoot
    }
    $saved = @{}
    $settings = @{
        UV_PYTHON_INSTALL_DIR = (Join-Path $RuntimeRoot "python")
        UV_PROJECT_ENVIRONMENT = (Join-Path $RuntimeRoot "venv")
        UV_PYTHON_PREFERENCE = "only-managed"
        # Hard links would keep the ACL of the developer's private uv cache.
        UV_LINK_MODE = "copy"
    }
    foreach ($name in $settings.Keys) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, $settings[$name])
    }
    try {
        Invoke-Native $Uv @("python", "install", $PythonVersion)
        Invoke-Native $Uv @("sync", "--project", $AppRoot, "--python", $PythonVersion,
            "--frozen", "--no-dev", "--no-install-project")
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    }
    if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) { throw "runtime Python is missing: $PythonExe" }
    $sitePackages = Join-Path $RuntimeRoot "venv\Lib\site-packages"
    [IO.File]::WriteAllText((Join-Path $sitePackages "quant_research_os.pth"), "$AppRoot\src`n")
    # Drop any owner or ACL that came along with a file; only the inherited ACL remains.
    Invoke-Native "icacls" @($RuntimeRoot, "/setowner", "*S-1-5-32-544", "/T", "/L", "/Q")
    Invoke-Native "icacls" @($RuntimeRoot, "/reset", "/T", "/L", "/Q")
}

function Grant-BatchLogonRight {
    param([string]$Sid)
    # LsaAddAccountRights adds one right to one account and leaves every other holder alone.
    if (-not ("QuantResearchOS.Lsa" -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security.Principal;
namespace QuantResearchOS {
    public static class Lsa {
        [StructLayout(LayoutKind.Sequential)]
        struct Attributes { public int Length; public IntPtr Root, Name; public int Flags; public IntPtr Descriptor, Quality; }
        [StructLayout(LayoutKind.Sequential)]
        struct UnicodeString { public ushort Length, MaximumLength; public IntPtr Buffer; }
        [DllImport("advapi32.dll")]
        static extern uint LsaOpenPolicy(IntPtr system, ref Attributes attributes, int access, out IntPtr policy);
        [DllImport("advapi32.dll")]
        static extern uint LsaAddAccountRights(IntPtr policy, byte[] sid, UnicodeString[] rights, int count);
        [DllImport("advapi32.dll")]
        static extern int LsaClose(IntPtr policy);
        [DllImport("advapi32.dll")]
        static extern int LsaNtStatusToWinError(uint status);
        static void Check(uint status) { if (status != 0) throw new Win32Exception(LsaNtStatusToWinError(status)); }
        public static void Add(string sid, string right) {
            var identifier = new SecurityIdentifier(sid);
            var bytes = new byte[identifier.BinaryLength];
            identifier.GetBinaryForm(bytes, 0);
            var attributes = new Attributes { Length = Marshal.SizeOf(typeof(Attributes)) };
            IntPtr policy;
            // POLICY_CREATE_ACCOUNT | POLICY_LOOKUP_NAMES
            Check(LsaOpenPolicy(IntPtr.Zero, ref attributes, 0x10 | 0x800, out policy));
            var name = new UnicodeString {
                Buffer = Marshal.StringToHGlobalUni(right),
                Length = (ushort)(right.Length * 2), MaximumLength = (ushort)(right.Length * 2 + 2) };
            try { Check(LsaAddAccountRights(policy, bytes, new[] { name }, 1)); }
            finally { Marshal.FreeHGlobal(name.Buffer); LsaClose(policy); }
        }
    }
}
'@
    }
    [QuantResearchOS.Lsa]::Add($Sid, "SeBatchLogonRight")
}

function Assert-OnlyWriter {
    # A task under another name would write the same partitions, possibly without the vault lock.
    foreach ($task in @(Get-ScheduledTask)) {
        if ($task.TaskPath -eq "\" -and $task.TaskName -eq $TaskName) { continue }
        foreach ($action in @($task.Actions)) {
            if ($action.PSObject.Properties["Arguments"] -and $action.Arguments -like "*evaluation.prospective.binance_ingestor*") {
                throw "another task runs the ingestor; delete it first: $($task.TaskPath)$($task.TaskName)"
            }
        }
    }
}

function Wait-NoIngestor {
    # Also finds a run whose task was deleted or replaced while it was active.
    $waited = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $running = @(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like "*evaluation.prospective.binance_ingestor*" })
        if ($running.Count -eq 0) { return }
        if ($waited.Elapsed.TotalSeconds -ge $FirstRunTimeoutSec) { throw "an earlier ingestor run is still active: process $($running[0].ProcessId)" }
        Start-Sleep -Seconds 2
    }
}

function Wait-TaskSuccess {
    param([string]$Name, $PreviousRun = $null)
    $waited = [Diagnostics.Stopwatch]::StartNew()
    do {
        Start-Sleep -Seconds 2
        $info = Get-ScheduledTaskInfo -TaskName $Name
        $result = $info.LastTaskResult
        $state = [string](Get-ScheduledTask -TaskName $Name).State
        # 0x41303: has not run yet, 0x41301: still running.
        $finished = $info.LastRunTime -ne $PreviousRun -and $result -notin @(0x41301, 0x41303) -and $state -notin @("Running", "Queued")
    } while (-not $finished -and $waited.Elapsed.TotalSeconds -lt $FirstRunTimeoutSec)
    if (-not $finished) { throw "$Name did not finish within $FirstRunTimeoutSec s" }
    if ($result -ne 0) { throw ("$Name failed with result 0x{0:X}" -f $result) }
}

function Invoke-FirstRun {
    param($Principal, $Settings)
    # A one-off name without a trigger: no other launch can be mistaken for this one. Its own
    # directory on the vault proves the access without touching the daily task's partitions.
    # The account can write there, so an elevated recursive delete would not be safe.
    $id = [Guid]::NewGuid().ToString("N")
    $name = "${TaskName}_FirstRun_$id"
    $scratch = Join-Path $VaultRoot "first-run-$id"
    $Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "$CommandArgs --vault-root $scratch --check-configured-vault" -WorkingDirectory $AppRoot
    Register-ScheduledTask -TaskName $name -Action $Action -Principal $Principal -Settings $Settings | Out-Null
    try {
        Start-ScheduledTask -TaskName $name
        Wait-TaskSuccess -Name $name
    } finally {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
    }
}

function Restore-PreviousTask {
    param([string]$Xml)
    # An active run is left to finish: stopping it could separate a partition from its receipt.
    try { Wait-NoIngestor } catch { Write-Host "STILL ACTIVE: $($_.Exception.Message). Wait until it has ended before starting another run." }
    if ($Xml) {
        Register-ScheduledTask -TaskName $TaskName -Xml $Xml -Force | Out-Null
        $state = [string](Get-ScheduledTask -TaskName $TaskName -TaskPath "\").State
        Write-Host "The previous daily task was restored (state: $state). It was not started."
    } else {
        Unregister-ScheduledTask -TaskName $TaskName -TaskPath "\" -Confirm:$false
        Write-Host "The new daily task was removed; there was none before."
    }
    $pending = [DateTime]::UtcNow.AddDays(-1).ToString("yyyy-MM-dd")
    Write-Host "PENDING: the capture of $pending (UTC) may be incomplete. Check its entries in the vault manifest."
    Write-Host "To repeat it, rerun this script or start the daily task before the next 00:00 UTC (enable it first if it is disabled)."
}

if ($DryRun) {
    Write-Output "DryRun: TaskName=$TaskName Account=$Account Time=$TriggerTimeLocal (00:15 UTC) Dir=$AppRoot Execute=$PythonExe Arguments=$CommandArgs"
    return
}

$identity = New-Object System.Security.Principal.WindowsPrincipal(
    [System.Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $identity.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "register_prospective_task.ps1 must run as Administrator."
    exit 1
}

$staged = $false
$replaced = $false
$previousTask = ""
try {
    $user = Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
    if ($null -eq $user) { throw "local account $Account does not exist; run bootstrap_zones_windows.ps1 first" }
    $uv = (Get-Command $UvPath -CommandType Application | Select-Object -First 1).Source

    Assert-OnlyWriter
    & (Join-Path $RepoRoot "scripts\verify_zone_acl.ps1") -VaultRoot $VaultRoot -Recurse
    if ($LASTEXITCODE -ne 0) { throw "the zone ACLs do not verify; run bootstrap_zones_windows.ps1 first" }

    Initialize-DeployRoot
    # Always a new directory: a failed deployment never touches the one in use.
    New-Item -ItemType Directory -Path $RuntimeRoot | Out-Null
    $staged = $true
    Install-Runtime -Uv $uv
    Assert-AdminOnly -Path $RuntimeRoot -Recurse
    Grant-BatchLogonRight -Sid $user.SID.Value

    $Action = New-ScheduledTaskAction -Execute $PythonExe -Argument $CommandArgs -WorkingDirectory $AppRoot
    $Trigger = New-ScheduledTaskTrigger -Daily -At $TriggerTimeLocal
    $Principal = New-ScheduledTaskPrincipal `
        -UserId "$env:COMPUTERNAME\$Account" `
        -LogonType S4U `
        -RunLevel Limited
    $Settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -DontStopOnIdleEnd `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    $staged = $false  # From here on a process may use the files: they are kept, even on failure.
    Write-Host "running the deployment once as $Account"
    Invoke-FirstRun -Principal $Principal -Settings $Settings
    # Runs of tasks that no longer exist must end before the new trigger becomes active. The
    # daily task's own earlier run cannot overlap: the scheduler allows one instance of it.
    Wait-NoIngestor
    # The full list, so that a failed query is an error and never looks like a missing task.
    if (@(Get-ScheduledTask | Where-Object { $_.TaskPath -eq "\" -and $_.TaskName -eq $TaskName }).Count -gt 0) {
        $previousTask = [string](Export-ScheduledTask -TaskName $TaskName -TaskPath "\")
    }
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger $Trigger `
        -Principal $Principal `
        -Settings $Settings `
        -Description "Daily Day-1 Prospective Vault Ingestor (00:15 UTC / 09:15 KST) writing to Zone B G: vault." `
        -Force | Out-Null
    $replaced = $true  # Only now: a rejected registration leaves the previous task as it was.
    # Every run that starts from now on uses the new deployment. Once the earlier ones are gone,
    # a start with another timestamp is one of those. Timestamps have whole seconds.
    Wait-NoIngestor
    $previousRun = (Get-ScheduledTaskInfo -TaskName $TaskName).LastRunTime
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName $TaskName
    Wait-TaskSuccess -Name $TaskName -PreviousRun $previousRun
} catch {
    Write-Host "FAIL: $($_.Exception.Message)"
    if ($replaced) {
        try { Restore-PreviousTask -Xml $previousTask } catch {
            Write-Host "FAIL: could not restore the previous daily task: $($_.Exception.Message)"
        }
    }
    if ($staged -and -not $replaced) {
        try { Remove-Item -LiteralPath $RuntimeRoot -Recurse -Force } catch {
            Write-Host "FAIL: could not remove ${RuntimeRoot}: $($_.Exception.Message)"
        }
    }
    exit 1
}

Write-Host "Prospective Vault task registered and verified."
exit 0

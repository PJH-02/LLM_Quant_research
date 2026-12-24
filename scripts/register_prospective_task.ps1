<#
.SYNOPSIS
  Deploy the ingestor runtime and register the daily Prospective Vault task (run as Administrator).
.DESCRIPTION
  The task runs as the Zone B account, which cannot read the developer's profile: neither the
  repository, nor uv, nor the per-user Python. The script therefore
    1. deploys src, policies, a private Python and the locked dependencies to a new directory
       below Program Files, and verifies that only administrators can write or replace it,
    2. grants the account the "Log on as a batch job" right,
    3. runs the deployment once through a separate one-off task and requires exit code 0,
    4. only then replaces the daily task and removes this task's older deployments.
  A failure before step 4 leaves the existing daily task and its deployment untouched.
  Rerun it after every change to the ingestor: the task never reads the repository.
  -DryRun prints the task definition and changes nothing.
#>
[CmdletBinding()]
param(
    [string]$TaskName = "QuantResearchOS_ProspectiveVault_Daily",
    [string]$Account = "quant_eval",
    [string]$RepoRoot = "",
    [string]$UvPath = "uv",
    [int]$FirstRunTimeoutSec = 900,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $RepoRoot = Split-Path -Parent $ScriptDir
}

# The name becomes a directory below Program Files and a task in the root folder.
if ($TaskName -notmatch '^[A-Za-z0-9_-]{1,80}$') { throw "TaskName may contain only letters, digits, _ and -: $TaskName" }

$PythonVersion = "3.12"
# Not a parameter, and asked from Windows rather than from the environment.
$ProgramFiles = [Environment]::GetFolderPath("ProgramFiles")
$DeployRoot = Join-Path $ProgramFiles "QuantResearchOS"
# One directory per task: cleanup never touches a deployment another task uses.
$TaskRoot = Join-Path $DeployRoot $TaskName
$RuntimeRoot = Join-Path $TaskRoot ("runtime-" + [DateTime]::UtcNow.ToString("yyyyMMddHHmmss") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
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
    Assert-PlainPath -Path $TaskRoot
    Assert-AdminOnly -Path $ProgramFiles
    if (-not (Test-Path -LiteralPath $DeployRoot)) { New-Item -ItemType Directory -Path $DeployRoot | Out-Null }
    # Owner Administrators; full control for SYSTEM and Administrators; read for Users. Not
    # inherited, so Program Files' CREATOR OWNER entry gives nobody rights to what they copy in.
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm("O:BAG:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)")
    [IO.Directory]::SetAccessControl($DeployRoot, $acl)
    if (-not (Test-Path -LiteralPath $TaskRoot)) { New-Item -ItemType Directory -Path $TaskRoot | Out-Null }
    Invoke-Native "icacls" @($TaskRoot, "/setowner", "*S-1-5-32-544", "/L", "/Q")
    Assert-PlainPath -Path $TaskRoot
    Assert-AdminOnly -Path $DeployRoot
    Assert-AdminOnly -Path $TaskRoot
}

function Enter-Registration {
    # Held until the script ends, so that one registration cannot remove another one's deployment.
    # The file is in the administrator-only directory and is released even after a crash.
    try { [IO.File]::Open((Join-Path $TaskRoot "registration.lock"), "OpenOrCreate", "ReadWrite", "None") }
    catch { throw "another registration of $TaskName is running: $($_.Exception.Message)" }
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

function Invoke-FirstRun {
    param($Action, $Principal, $Settings)
    # A one-off name without a trigger: no other launch can be mistaken for this one.
    $name = "${TaskName}_FirstRun_" + [Guid]::NewGuid().ToString("N")
    Register-ScheduledTask -TaskName $name -Action $Action -Principal $Principal -Settings $Settings | Out-Null
    try {
        Start-ScheduledTask -TaskName $name
        $deadline = (Get-Date).AddSeconds($FirstRunTimeoutSec)
        do {
            Start-Sleep -Seconds 2
            $result = (Get-ScheduledTaskInfo -TaskName $name).LastTaskResult
            $state = [string](Get-ScheduledTask -TaskName $name).State
            # 0x41303: has not run yet, 0x41301: still running.
            $finished = $result -notin @(0x41301, 0x41303) -and $state -notin @("Running", "Queued")
        } while (-not $finished -and (Get-Date) -lt $deadline)
        if (-not $finished) { throw "the first run did not finish within $FirstRunTimeoutSec s" }
        if ($result -ne 0) { throw ("the first run failed with result 0x{0:X}" -f $result) }
    } finally {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
    }
}

function Remove-StaleFirstRuns {
    # Left behind only if an earlier registration was killed; they still refer to its deployment.
    foreach ($task in @(Get-ScheduledTask -TaskName "${TaskName}_FirstRun_*" -ErrorAction SilentlyContinue)) {
        Stop-ScheduledTask -TaskName $task.TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $task.TaskName -Confirm:$false
    }
}

function Assert-DailyTaskIdle {
    # The installed version may not take the vault lock: never let its run overlap the first run.
    $daily = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -eq $daily) { return }
    if ([string]$daily.State -in @("Running", "Queued")) { throw "$TaskName is running now; try again when it has finished" }
    $next = (Get-ScheduledTaskInfo -TaskName $TaskName).NextRunTime
    if ($null -ne $next -and $next -lt (Get-Date).AddSeconds($FirstRunTimeoutSec + 300)) {
        throw "$TaskName is due at $next; try again after that run"
    }
}

function Remove-OldRuntimes {
    # An instance of the replaced definition may still be running from its deployment.
    if ([string](Get-ScheduledTask -TaskName $TaskName).State -eq "Running") {
        Write-Host "older deployments kept: a previous run is still active. The next registration removes them."
        return
    }
    Get-ChildItem -LiteralPath $TaskRoot -Directory -Filter "runtime-*" |
        Where-Object { $_.FullName -ne $RuntimeRoot } |
        Remove-Item -Recurse -Force -ErrorAction Continue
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
$lock = $null
try {
    $user = Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
    if ($null -eq $user) { throw "local account $Account does not exist; run bootstrap_zones_windows.ps1 first" }
    $uv = (Get-Command $UvPath -CommandType Application | Select-Object -First 1).Source

    Initialize-DeployRoot
    $lock = Enter-Registration
    Remove-StaleFirstRuns
    Assert-DailyTaskIdle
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
    Assert-DailyTaskIdle
    Write-Host "running the deployment once as $Account"
    Invoke-FirstRun -Action $Action -Principal $Principal -Settings $Settings
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger $Trigger `
        -Principal $Principal `
        -Settings $Settings `
        -Description "Daily Day-1 Prospective Vault Ingestor (00:15 UTC / 09:15 KST) writing to Zone B G: vault." `
        -Force | Out-Null
    $replaced = $true
    Remove-OldRuntimes
} catch {
    Write-Host "FAIL: $($_.Exception.Message)"
    if ($replaced) {
        Write-Host "The daily task was replaced and verified; only the cleanup of older deployments failed."
    } elseif ($staged) {
        try { Remove-Item -LiteralPath $RuntimeRoot -Recurse -Force } catch {
            Write-Host "FAIL: could not remove ${RuntimeRoot}: $($_.Exception.Message)"
        }
    }
    exit 1
} finally {
    if ($null -ne $lock) { $lock.Dispose() }
}

Write-Host "Prospective Vault task registered and verified."
exit 0

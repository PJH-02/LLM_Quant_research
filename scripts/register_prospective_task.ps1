<#
.SYNOPSIS
  Deploy the ingestor runtime and register the daily Prospective Vault task (run as Administrator).
.DESCRIPTION
  The task runs as the Zone B account, which cannot read the developer's profile: neither the
  repository, nor uv, nor the per-user Python. The script therefore
    1. deploys src, policies, a private Python and the locked dependencies to a new directory
       below Program Files, which only administrators can create, write or replace,
    2. grants the account the "Log on as a batch job" right,
    3. registers the task, runs it once and requires that run to exit 0,
    4. on success removes older deployments; on failure restores the previous task.
  Rerun it after every change to the ingestor: the task never reads the repository.
  -DryRun prints the task definition and changes nothing.
#>
[CmdletBinding()]
param(
    [string]$TaskName = "QuantResearchOS_ProspectiveVault_Daily",
    [string]$Account = "quant_eval",
    [string]$RepoRoot = "",
    [string]$DeployRoot = (Join-Path $env:ProgramFiles "QuantResearchOS"),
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

$PythonVersion = "3.12"
$RuntimeRoot = Join-Path $DeployRoot ("runtime-" + [DateTime]::UtcNow.ToString("yyyyMMddHHmmssfff"))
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

function Assert-PlainDirectory {
    param([string]$Dir)
    $item = Get-Item -LiteralPath $Dir -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "refusing to deploy through a file, junction or symbolic link: $Dir"
    }
}

function Install-Runtime {
    param([string]$Uv)
    if (-not (Test-Path -LiteralPath $DeployRoot)) { New-Item -ItemType Directory -Path $DeployRoot | Out-Null }
    Assert-PlainDirectory -Dir $DeployRoot
    # Always a new directory: a failed deployment never touches the one in use.
    New-Item -ItemType Directory -Path $RuntimeRoot | Out-Null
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
    # Drop any ACL or owner that came along with a file; only the inherited ones remain.
    Invoke-Native "icacls" @($RuntimeRoot, "/reset", "/T", "/L", "/Q")
    Invoke-Native "icacls" @($RuntimeRoot, "/setowner", "*S-1-5-32-544", "/T", "/L", "/Q")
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
    # The scheduler keeps whole seconds: wait until a new run must carry a later timestamp.
    $previousRun = (Get-ScheduledTaskInfo -TaskName $TaskName).LastRunTime
    while ($null -ne $previousRun -and (Get-Date) -lt $previousRun.AddSeconds(2)) { Start-Sleep -Milliseconds 200 }
    Start-ScheduledTask -TaskName $TaskName
    $deadline = (Get-Date).AddSeconds($FirstRunTimeoutSec)
    do {
        Start-Sleep -Seconds 2
        $info = Get-ScheduledTaskInfo -TaskName $TaskName
        $state = [string](Get-ScheduledTask -TaskName $TaskName).State
        $launched = $null -ne $info.LastRunTime -and $info.LastRunTime -ne $previousRun
        # 0x41303: has not run yet, 0x41301: still running.
        $finished = $launched -and $info.LastTaskResult -notin @(0x41301, 0x41303) -and $state -ne "Running" -and $state -ne "Queued"
    } while (-not $finished -and (Get-Date) -lt $deadline)
    if (-not $finished) { throw "the first task run did not finish within $FirstRunTimeoutSec s" }
    if ($info.LastTaskResult -ne 0) {
        throw ("the first task run failed with result 0x{0:X}" -f $info.LastTaskResult)
    }
}

function Restore-PreviousTask {
    param([string]$Xml)
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($Xml) {
        Register-ScheduledTask -TaskName $TaskName -Xml $Xml -Force | Out-Null
    } else {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    }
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

$previousTask = $null
$registered = $false
try {
    $user = Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
    if ($null -eq $user) { throw "local account $Account does not exist; run bootstrap_zones_windows.ps1 first" }
    $uv = (Get-Command $UvPath -CommandType Application | Select-Object -First 1).Source

    Install-Runtime -Uv $uv
    Grant-BatchLogonRight -Sid $user.SID.Value

    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        $previousTask = Export-ScheduledTask -TaskName $TaskName
    }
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
    $registered = $true
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $Action `
        -Trigger $Trigger `
        -Principal $Principal `
        -Settings $Settings `
        -Description "Daily Day-1 Prospective Vault Ingestor (00:15 UTC / 09:15 KST) writing to Zone B G: vault." `
        -Force | Out-Null
    Write-Host "task registered: $TaskName; running it once as $Account"
    Invoke-FirstRun
} catch {
    Write-Host "FAIL: $($_.Exception.Message)"
    try {
        if ($registered) { Restore-PreviousTask -Xml $previousTask }
        if (Test-Path -LiteralPath $RuntimeRoot) { Remove-Item -LiteralPath $RuntimeRoot -Recurse -Force }
    } catch {
        Write-Host "FAIL: rollback was incomplete: $($_.Exception.Message)"
    }
    exit 1
}

Get-ChildItem -LiteralPath $DeployRoot -Directory -Filter "runtime-*" |
    Where-Object { $_.FullName -ne $RuntimeRoot } |
    Remove-Item -Recurse -Force -ErrorAction Continue

Write-Host "Prospective Vault task registered and verified."
exit 0

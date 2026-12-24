<#
.SYNOPSIS
  Deploy the ingestor runtime and register the daily Prospective Vault task (run as Administrator).
.DESCRIPTION
  The task runs as the Zone B account, which cannot read the developer's profile: neither the
  repository, nor uv, nor the per-user Python. The script therefore
    1. copies src, policies, pyproject.toml and uv.lock to $RuntimeRoot\app,
    2. installs a machine-local Python and the locked dependencies next to it,
    3. makes $RuntimeRoot read-only for everybody but SYSTEM and Administrators,
    4. grants the account the "Log on as a batch job" right,
    5. registers the task, runs it once and fails unless that run exits 0.
  Rerun it after every change to the ingestor: the task never reads the repository.
  -DryRun prints the task definition and changes nothing.
#>
[CmdletBinding()]
param(
    [string]$TaskName = "QuantResearchOS_ProspectiveVault_Daily",
    [string]$Account = "quant_eval",
    [string]$RepoRoot = "",
    [string]$RuntimeRoot = "C:\QuantResearchOS\runtime",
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
$AppRoot = Join-Path $RuntimeRoot "app"
$PythonExe = Join-Path $RuntimeRoot "venv\Scripts\python.exe"

# Derive local trigger time from 00:15 UTC (09:15 KST on UTC+9 hosts).
$TriggerDateTimeLocal = [DateTime]::SpecifyKind([DateTime]::UtcNow.Date.AddMinutes(15), 'Utc').ToLocalTime()
$TriggerTimeLocal = $TriggerDateTimeLocal.ToString("HH:mm")
$CommandArgs = "-m evaluation.prospective.binance_ingestor --date yesterday"
$WrappedCommand = "set `"PYTHONUTF8=1`" && set `"PYTHONDONTWRITEBYTECODE=1`" && set `"PYTHONPATH=$AppRoot\src`" && `"$PythonExe`" $CommandArgs"

function Invoke-Native {
    param([string]$Exe, [string[]]$NativeArgs, [int]$MaxOkExit = 0)
    # Native stderr (uv progress) must not become a terminating error under PS 5.1.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Exe @NativeArgs | Out-Host } finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -gt $MaxOkExit) { throw "$Exe $($NativeArgs -join ' ') failed with exit code $LASTEXITCODE" }
}

function Set-RuntimeAcl {
    param([string]$Dir)
    # Files executed by the task must not be writable by any ordinary account.
    Invoke-Native "icacls" @($Dir, "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F",
        "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX", "/Q")
}

function Install-Runtime {
    param([string]$Uv)
    # Lock the directory down before anything executable is placed in it.
    New-Item -ItemType Directory -Force -Path $RuntimeRoot | Out-Null
    Set-RuntimeAcl -Dir $RuntimeRoot
    Get-ChildItem -LiteralPath $RuntimeRoot -Force | ForEach-Object {
        Invoke-Native "icacls" @($_.FullName, "/reset", "/T", "/C", "/Q")
    }
    New-Item -ItemType Directory -Force -Path $AppRoot | Out-Null
    foreach ($tree in @("src", "policies")) {
        # robocopy exit codes below 8 mean success.
        Invoke-Native "robocopy" @((Join-Path $RepoRoot $tree), (Join-Path $AppRoot $tree),
            "/MIR", "/XD", "__pycache__", "/NFL", "/NDL", "/NJH", "/NJS", "/NP") -MaxOkExit 7
    }
    foreach ($file in @("pyproject.toml", "uv.lock")) {
        Copy-Item -LiteralPath (Join-Path $RepoRoot $file) -Destination $AppRoot -Force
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
}

function Grant-BatchLogonRight {
    param([string]$Sid)
    $work = Join-Path $env:TEMP ("qros-rights-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        $current = Join-Path $work "current.inf"
        Invoke-Native "secedit" @("/export", "/cfg", $current, "/areas", "USER_RIGHTS", "/quiet")
        $holders = Get-BatchLogonHolders -Lines (Get-Content -LiteralPath $current)
        if ($holders -contains "*$Sid") { return }
        $wanted = @($holders) + "*$Sid"
        $new = Join-Path $work "new.inf"
        @("[Unicode]", "Unicode=yes", "[Version]", 'signature="$CHICAGO$"', "Revision=1",
            "[Privilege Rights]", "SeBatchLogonRight = $($wanted -join ',')") |
            Set-Content -LiteralPath $new -Encoding Unicode
        Invoke-Native "secedit" @("/configure", "/db", (Join-Path $work "rights.sdb"), "/cfg", $new,
            "/areas", "USER_RIGHTS", "/quiet")
    } finally {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}

function Get-BatchLogonHolders {
    param([string[]]$Lines)
    # secedit replaces the whole list, so every existing holder has to be written back.
    foreach ($line in $Lines) {
        if ($line -match '^\s*SeBatchLogonRight\s*=\s*(.+?)\s*$') {
            return @($Matches[1] -split '\s*,\s*' | Where-Object { $_ })
        }
    }
    throw "SeBatchLogonRight was not exported; refusing to replace an unknown list"
}

function Invoke-FirstRun {
    $started = (Get-Date).AddSeconds(-2)
    Start-ScheduledTask -TaskName $TaskName
    $deadline = (Get-Date).AddSeconds($FirstRunTimeoutSec)
    do {
        Start-Sleep -Seconds 2
        $info = Get-ScheduledTaskInfo -TaskName $TaskName
        $state = [string](Get-ScheduledTask -TaskName $TaskName).State
        $finished = $info.LastRunTime -ge $started -and $state -ne "Running" -and $state -ne "Queued"
    } while (-not $finished -and (Get-Date) -lt $deadline)
    if (-not $finished) { throw "the first task run did not finish within $FirstRunTimeoutSec s" }
    if ($info.LastTaskResult -ne 0) {
        throw ("the first task run failed with result 0x{0:X}" -f $info.LastTaskResult)
    }
}

if ($DryRun) {
    Write-Output "DryRun: TaskName=$TaskName Account=$Account Time=$TriggerTimeLocal (00:15 UTC) Dir=$AppRoot Command=$WrappedCommand"
    return
}

$identity = New-Object System.Security.Principal.WindowsPrincipal(
    [System.Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $identity.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "register_prospective_task.ps1 must run as Administrator."
    exit 1
}

try {
    $user = Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
    if ($null -eq $user) { throw "local account $Account does not exist; run bootstrap_zones_windows.ps1 first" }
    $uv = (Get-Command $UvPath -CommandType Application | Select-Object -First 1).Source

    Install-Runtime -Uv $uv
    Grant-BatchLogonRight -Sid $user.SID.Value

    $Action = New-ScheduledTaskAction `
        -Execute "cmd.exe" `
        -Argument "/d /s /c `"$WrappedCommand`"" `
        -WorkingDirectory $AppRoot
    $Trigger = New-ScheduledTaskTrigger -Daily -At $TriggerTimeLocal
    $Principal = New-ScheduledTaskPrincipal `
        -UserId "$env:COMPUTERNAME\$Account" `
        -LogonType S4U `
        -RunLevel Limited
    $Settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -DontStopOnIdleEnd `
        -ExecutionTimeLimit (New-TimeSpan -Hours 2)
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
    exit 1
}

Write-Host "Prospective Vault task registered and verified."
exit 0

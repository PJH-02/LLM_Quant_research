[CmdletBinding()]
param(
    [string]$TaskName = "QuantResearchOS_ProspectiveVault_Daily",
    [string]$Account = "quant_eval",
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

# Derive local trigger time from 00:15 UTC (09:15 KST on UTC+9 hosts).
$TriggerDateTimeLocal = [DateTime]::SpecifyKind([DateTime]::UtcNow.Date.AddMinutes(15), 'Utc').ToLocalTime()
$TriggerTimeLocal = $TriggerDateTimeLocal.ToString("HH:mm")
$CommandArgs = "run python -m evaluation.prospective.binance_ingestor --date yesterday"
$WrappedCommand = "set `"PYTHONUTF8=1`" && $UvPath $CommandArgs"

$Action = New-ScheduledTaskAction `
    -Execute "cmd.exe" `
    -Argument "/c $WrappedCommand" `
    -WorkingDirectory $RepoRoot

$Trigger = New-ScheduledTaskTrigger -Daily -At $TriggerTimeLocal
$Principal = New-ScheduledTaskPrincipal `
    -UserId $Account `
    -LogonType S4U `
    -RunLevel Limited

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopOnIdleEnd `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)

if ($DryRun) {
    Write-Output "DryRun: TaskName=$TaskName Account=$Account Time=$TriggerTimeLocal (00:15 UTC) Dir=$RepoRoot Command=$WrappedCommand"
    return
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Description "Daily Day-1 Prospective Vault Ingestor (00:15 UTC / 09:15 KST) writing to Zone B G: vault." `
    -Force

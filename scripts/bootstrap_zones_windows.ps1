<#
.SYNOPSIS
  Create Zone A/B/C local accounts, directories and NTFS ACLs (run once, as Administrator).
.DESCRIPTION
  Idempotent. Accounts: quant_dev (Zone A), quant_eval (Zone B), wq_user (Zone C).
  Each zone directory has inheritance removed and grants only SYSTEM, Administrators and
  its own account. -ApplyDeny additionally writes explicit Deny ACEs for the other zones'
  accounts. Passwords are read interactively (Read-Host -AsSecureString) unless
  -GeneratePassword is given (random, discarded after account creation).
#>
[CmdletBinding()]
param(
    [string]$BaseRoot = "C:\QuantResearchOS\zones",
    [string]$VaultRoot = "G:\QuantResearch_ZoneB_Vault",
    [switch]$ApplyDeny,
    [switch]$GeneratePassword
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"

$principal = New-Object System.Security.Principal.WindowsPrincipal(
    [System.Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "bootstrap_zones_windows.ps1 must run as Administrator."
    exit 1
}

$zones = @(
    @{ Name = "zone_a"; Account = "quant_dev";  Extra = @("cache") },
    @{ Name = "zone_b"; Account = "quant_eval"; Extra = @("secrets") },
    @{ Name = "zone_c"; Account = "wq_user";    Extra = @("vault", "wqb_sessions") }
)

function New-RandomSecurePassword {
    $bytes = New-Object byte[] 24
    $rng = New-Object System.Security.Cryptography.RNGCryptoServiceProvider
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $plain = "Zq1!" + [Convert]::ToBase64String($bytes)
    return (ConvertTo-SecureString -String $plain -AsPlainText -Force)
}

function Ensure-ZoneAccount {
    param([string]$Account)
    $existing = Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        Write-Host "account exists: $Account"
        return
    }
    if ($GeneratePassword) {
        $secure = New-RandomSecurePassword
    } else {
        $secure = Read-Host -AsSecureString -Prompt "Password for new local account $Account"
    }
    New-LocalUser -Name $Account -Password $secure -PasswordNeverExpires `
        -Description "Quant Research OS zone account" | Out-Null
    Write-Host "account created: $Account"
}

function Set-ZoneAcl {
    param([string]$Dir, [string]$Account, [string[]]$OtherAccounts)
    if (-not (Test-Path -LiteralPath $Dir)) {
        New-Item -ItemType Directory -Path $Dir -Force | Out-Null
    }
    & icacls $Dir /inheritance:r | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls /inheritance:r failed for $Dir" }
    & icacls $Dir /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "${Account}:(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls grant failed for $Dir" }
    if ($ApplyDeny) {
        foreach ($other in $OtherAccounts) {
            & icacls $Dir /deny "${other}:(OI)(CI)F" | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "icacls deny failed for $Dir ($other)" }
        }
    }
    Write-Host "acl applied: $Dir -> $Account"
}

foreach ($z in $zones) { Ensure-ZoneAccount -Account $z.Account }

if (-not (Test-Path -LiteralPath $BaseRoot)) {
    New-Item -ItemType Directory -Path $BaseRoot -Force | Out-Null
}

foreach ($z in $zones) {
    $others = @($zones | Where-Object { $_.Account -ne $z.Account } | ForEach-Object { $_.Account })
    $zoneDir = Join-Path $BaseRoot $z.Name
    Set-ZoneAcl -Dir $zoneDir -Account $z.Account -OtherAccounts $others
    foreach ($sub in $z.Extra) {
        $subDir = Join-Path $zoneDir $sub
        if (-not (Test-Path -LiteralPath $subDir)) {
            New-Item -ItemType Directory -Path $subDir -Force | Out-Null
        }
    }
}

$vaultDrive = Split-Path -Qualifier $VaultRoot
if (Test-Path -LiteralPath ($vaultDrive + "\")) {
    $zoneB = $zones | Where-Object { $_.Name -eq "zone_b" }
    $others = @($zones | Where-Object { $_.Account -ne $zoneB.Account } | ForEach-Object { $_.Account })
    Set-ZoneAcl -Dir $VaultRoot -Account $zoneB.Account -OtherAccounts $others
} else {
    Write-Warning "Vault drive $vaultDrive not present; Zone B sealed vault ACL skipped."
}

Write-Host "Zone bootstrap complete."
exit 0

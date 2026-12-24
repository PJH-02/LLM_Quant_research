<#
.SYNOPSIS
  Create Zone A/B/C local accounts, directories and NTFS ACLs (run once, as Administrator).
.DESCRIPTION
  Idempotent. The zone accounts are disabled while the directories are checked and changed;
  the script stops if one of their processes is running. Accounts: quant_dev (Zone A), quant_eval (Zone B), wq_user (Zone C).
  Each zone directory (and the Zone B sealed vault, which is REQUIRED) is reset with
  icacls /reset /T so pre-existing explicit grants and protected child ACLs are dropped,
  then inheritance is removed and only SYSTEM, Administrators and its own account are
  granted. -ApplyDeny additionally writes explicit Deny ACEs for the other zones'
  accounts. The run ends with verify_zone_acl.ps1 -Recurse and exits 1 on any leftover. Passwords are read interactively (Read-Host -AsSecureString) unless
  -GeneratePassword is given (random, discarded after account creation). The scheduled
  task needs no password; to sign in as an account later, an Administrator can set a new one
  with Set-LocalUser. Afterwards run the remaining setup from an elevated shell as well:
  python -m evaluation.trust_setup, then register_prospective_task.ps1.
#>
[CmdletBinding()]
param(
    [switch]$ApplyDeny,
    [switch]$GeneratePassword
)

# Fixed, as in policies/zones.yaml: ownership and ACLs below these directories are replaced.
$BaseRoot = "C:\QuantResearchOS\zones"
$VaultRoot = "G:\QuantResearch_ZoneB_Vault"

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

function Assert-ZoneDirectory {
    param([string]$Dir)
    if (Test-Path -LiteralPath $Dir) {
        if (-not (Test-Path -LiteralPath $Dir -PathType Container)) {
            throw "zone path exists but is not a directory: $Dir"
        }
        return
    }
    New-Item -ItemType Directory -Path $Dir -Force | Out-Null
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) {
        throw "failed to create zone directory: $Dir"
    }
}

function Assert-RequiredVault {
    param([string]$Vault)
    $driveRoot = [System.IO.Path]::GetPathRoot($Vault)
    if ([string]::IsNullOrEmpty($driveRoot) -or
        -not (Test-Path -LiteralPath $driveRoot -PathType Container)) {
        throw "required Zone B sealed vault drive is not present: $Vault"
    }
    Assert-ZoneDirectory -Dir $Vault
}

function Invoke-Icacls {
    param([string[]]$IcaclsArgs)
    & icacls @IcaclsArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls $($IcaclsArgs -join ' ') failed" }
}

function Set-ZoneAcl {
    param([string]$Dir, [string]$Account, [string[]]$OtherAccounts)
    Assert-ZoneDirectory -Dir $Dir
    # /reset /T drops every explicit ACE (for example a pre-existing Everyone grant) on the
    # directory and on all descendants, including children with protected ACLs; only then is
    # inheritance cut and the exclusive allowlist written.
    # An owner can always rewrite the ACL, so ownership is taken first.
    Invoke-Icacls @($Dir, "/setowner", "*S-1-5-32-544", "/T", "/L", "/Q")
    Invoke-Icacls @($Dir, "/reset", "/T", "/C", "/L", "/Q")
    Invoke-Icacls @($Dir, "/inheritance:r")
    $owner = "$env:COMPUTERNAME\$Account"
    Invoke-Icacls @($Dir, "/grant:r", "NT AUTHORITY\SYSTEM:(OI)(CI)F", "BUILTIN\Administrators:(OI)(CI)F", "${owner}:(OI)(CI)M")
    if ($ApplyDeny) {
        foreach ($other in $OtherAccounts) {
            Invoke-Icacls @($Dir, "/deny", "$env:COMPUTERNAME\${other}:(OI)(CI)F")
        }
    }
    Write-Host "acl applied: $Dir -> $Account"
}

function Assert-DedicatedTree {
    param([string]$Vault)
    # Nothing is changed unless every existing directory is a real one and holds only zones.
    $parent = Split-Path -Parent $BaseRoot
    # Walked by hand: a link is reported before anything below it is listed.
    $pending = New-Object System.Collections.Generic.Stack[object]
    foreach ($dir in @($parent, $Vault)) {
        $item = Get-Item -LiteralPath $dir -Force -ErrorAction SilentlyContinue
        if ($null -ne $item) { $pending.Push($item) }
    }
    while ($pending.Count -gt 0) {
        $item = $pending.Pop()
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "zone path is a junction or symbolic link: $($item.FullName)"
        }
        # All names of a hard-linked file share one ACL, including names outside the zones.
        if ($item.PSObject.Properties["LinkType"] -and $item.LinkType -eq "HardLink") {
            throw "zone file has another hard-linked name: $($item.FullName)"
        }
        if ($item.PSIsContainer) {
            foreach ($child in @(Get-ChildItem -LiteralPath $item.FullName -Force)) { $pending.Push($child) }
        }
    }
    $allowed = @{ $parent = @(Split-Path -Leaf $BaseRoot); $BaseRoot = @($zones | ForEach-Object { $_.Name }) }
    foreach ($dir in $allowed.Keys) {
        if (-not (Test-Path -LiteralPath $dir)) { continue }
        foreach ($child in @(Get-ChildItem -LiteralPath $dir -Force)) {
            if ($child.Name -notin $allowed[$dir]) { throw "unexpected content, move it away first: $($child.FullName)" }
        }
    }
}

function Assert-NoZoneProcess {
    # Together with the disabled accounts: nobody can change the trees that are checked next.
    $names = @($zones | ForEach-Object { "$env:COMPUTERNAME\$($_.Account)" })
    # Several snapshots: one alone could miss a process that hands over to a child meanwhile.
    foreach ($attempt in 1..5) {
        $running = @(Get-Process -IncludeUserName | Where-Object { $_.UserName -in $names })
        if ($running.Count -gt 0) {
            throw "stop these zone processes first: $(($running | ForEach-Object { "$($_.ProcessName) ($($_.Id))" }) -join ', ')"
        }
        Start-Sleep -Milliseconds 300
    }
}

function Protect-ZoneBase {
    # Below C:\ every user inherits Modify, which would allow renaming or replacing whole zones.
    # The zone directories have their own protected ACLs and are not affected.
    foreach ($dir in @((Split-Path -Parent $BaseRoot), $BaseRoot)) {
        Assert-ZoneDirectory -Dir $dir
        Invoke-Icacls @($dir, "/setowner", "*S-1-5-32-544", "/Q")
        Invoke-Icacls @($dir, "/reset", "/Q")
        Invoke-Icacls @($dir, "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX")
    }
}

function Invoke-ZoneBootstrap {
    # Accounts first: a password prompt must not come between the check and the changes.
    foreach ($z in $zones) { Ensure-ZoneAccount -Account $z.Account }
    $enabled = @($zones | ForEach-Object { Get-LocalUser -Name $_.Account } | Where-Object { $_.Enabled })
    try {
        foreach ($user in $enabled) { Disable-LocalUser -SID $user.SID }
        Assert-NoZoneProcess
        Set-ZoneTree
    } finally {
        # Only those that were enabled before; one failure must not keep the others disabled.
        foreach ($user in $enabled) { Enable-LocalUser -SID $user.SID -ErrorAction Continue }
    }
}

function Set-ZoneTree {
    Assert-DedicatedTree -Vault $VaultRoot
    Assert-RequiredVault -Vault $VaultRoot
    Protect-ZoneBase

    foreach ($z in $zones) {
        $others = @($zones | Where-Object { $_.Account -ne $z.Account } | ForEach-Object { $_.Account })
        $zoneDir = Join-Path $BaseRoot $z.Name
        Set-ZoneAcl -Dir $zoneDir -Account $z.Account -OtherAccounts $others
        foreach ($sub in $z.Extra) {
            Assert-ZoneDirectory -Dir (Join-Path $zoneDir $sub)
        }
    }

    $zoneB = $zones | Where-Object { $_.Name -eq "zone_b" }
    $others = @($zones | Where-Object { $_.Account -ne $zoneB.Account } | ForEach-Object { $_.Account })
    Set-ZoneAcl -Dir $VaultRoot -Account $zoneB.Account -OtherAccounts $others

    # Fail closed: re-read every ACL, including descendant directories and files.
    $verify = Join-Path $PSScriptRoot "verify_zone_acl.ps1"
    & $verify -BaseRoot $BaseRoot -VaultRoot $VaultRoot -Recurse
    if ($LASTEXITCODE -ne 0) { throw "post-bootstrap ACL verification failed" }
}

try {
    Invoke-ZoneBootstrap
} catch {
    Write-Host "FAIL: $($_.Exception.Message)"
    exit 1
}

Write-Host "Zone bootstrap complete."
exit 0

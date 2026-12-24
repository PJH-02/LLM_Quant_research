<#
.SYNOPSIS
  Verify NTFS ACL isolation between Zone A/B/C (read-only).
.DESCRIPTION
  Each root requires inheritable full control for SYSTEM and Administrators and
  inheritable modify access for its local owner. The two other local zone accounts
  may have deny entries. All other entries are rejected. Every object must be owned by
  SYSTEM, Administrators or that zone's account, because an owner can rewrite the ACL.
  The directories above the zones must not be writable by anyone but administrators.
  With -Recurse, verify the required rights on every child directory and file.
  Inherited entries are accepted on descendants only. The sealed directory must
  also pass the required grants on to its children.
#>
[CmdletBinding()]
param(
    [string]$BaseRoot = "C:\QuantResearchOS\zones",
    [string]$ComputerName = $env:COMPUTERNAME,
    [switch]$Recurse
)

$ErrorActionPreference = "Stop"

function Test-ZoneAcl {
    param(
        [string]$Path,
        [string]$Owner,
        [switch]$Root,
        [switch]$RequireInheritable,
        [switch]$IsFile,
        [System.Collections.Generic.List[string]]$Failures
    )
    $lines = @(& icacls $Path)
    if ($LASTEXITCODE -ne 0) {
        $Failures.Add("icacls failed for $Path")
        return
    }

    $principalNames = @{
        "NT AUTHORITY\SYSTEM" = "SYSTEM"
        "SYSTEM" = "SYSTEM"
        "BUILTIN\Administrators" = "ADMIN"
        "Administrators" = "ADMIN"
        "$ComputerName\$Owner" = "OWNER"
    }
    $holder = (Get-Acl -LiteralPath $Path).Owner
    if (-not $principalNames[[string]$holder]) { $Failures.Add("$Path has an unexpected owner: $holder") }
    $otherAccounts = @(foreach ($account in @("quant_dev", "quant_eval", "wq_user")) {
        if ($account -ine $Owner) { "$ComputerName\$account" }
    })
    # icacls ends with a blank line and one summary. Windows translates its words; only the
    # counts are stable (1 processed, 0 failed). Undecodable text shows as ? or
    # U+FFFD. The summary is read here and nowhere else, so any other line that is not an
    # access entry fails below.
    if ($lines.Count -lt 2 -or ([string]$lines[-2]).Trim() -or
        [string]$lines[-1] -notmatch '^(?=.*\p{L})[^\d:()?\uFFFD]*1[^\d:()?\uFFFD]+0[^\d:()?\uFFFD]*$') {
        $Failures.Add("$Path has no verifiable icacls summary: $($lines | Select-Object -Last 1)")
        return
    }
    $lines = @($lines | Select-Object -First ($lines.Count - 1))
    $expected = @{ SYSTEM = "F"; ADMIN = "F"; OWNER = "M" }
    $seen = @{}
    foreach ($line in $lines) {
        $text = ([string]$line).Trim()
        if ($text.Length -gt $Path.Length -and
            $text.StartsWith($Path, [System.StringComparison]::OrdinalIgnoreCase) -and
            [char]::IsWhiteSpace($text[$Path.Length])) {
            $text = $text.Substring($Path.Length).Trim()
        }
        if (-not $text) { continue }
        if ($text -notmatch '^(?<id>[^:]+):(?<flags>(?:\((?:OI|CI|I|DENY)\))*)\((?<right>F|M|N)\)$') {
            $Failures.Add("$Path has unverifiable icacls output: $text")
            continue
        }
        $identity = $Matches['id']
        $right = $Matches['right']
        $flags = @{}
        foreach ($token in [regex]::Matches($Matches['flags'], '\(([^()]+)\)')) {
            $flag = $token.Groups[1].Value
            if ($flags.ContainsKey($flag)) {
                $Failures.Add("$Path has a repeated ACE flag: $text")
            }
            $flags[$flag] = $true
        }
        if ($Root -and $flags.ContainsKey("I")) {
            $Failures.Add("$Path has an inherited entry on a root: $text")
            continue
        }
        if ($IsFile -and ($flags.ContainsKey("OI") -or $flags.ContainsKey("CI"))) {
            $Failures.Add("$Path has inheritance flags on a file: $text")
            continue
        }
        if ($flags.ContainsKey("DENY") -or $right -eq "N") {
            if ($identity -notin $otherAccounts -or ($right -eq "N" -and $flags.ContainsKey("DENY"))) {
                $Failures.Add("$Path has an unexpected deny entry: $text")
            }
            continue
        }
        $kind = $principalNames[$identity]
        if (-not $kind) {
            $Failures.Add("$Path grants access to an unexpected principal: $text")
        } elseif ($right -ne $expected[$kind] -or
            ($RequireInheritable -and (-not $flags.ContainsKey("OI") -or -not $flags.ContainsKey("CI")))) {
            $Failures.Add("$Path grant for $kind has unexpected rights or flags: $text")
        } else {
            $seen[$kind] = $true
        }
    }
    foreach ($kind in $expected.Keys) {
        if (-not $seen.ContainsKey($kind)) {
            $Failures.Add("$Path is missing the required $kind grant (owner account: $Owner)")
        }
    }
}

function Test-BaseAcl {
    param([string]$Path, [System.Collections.Generic.List[string]]$Failures)
    $trusted = @("NT AUTHORITY\SYSTEM", "BUILTIN\Administrators")
    $acl = Get-Acl -LiteralPath $Path
    if ($acl.Owner -notin $trusted) { $Failures.Add("$Path has an unexpected owner: $($acl.Owner)") }
    foreach ($rule in $acl.Access) {
        # Write, append, delete, change permissions, take ownership, GENERIC_WRITE and GENERIC_ALL.
        # Inherit-only entries do not apply to the directory itself.
        if ($rule.AccessControlType -eq "Allow" -and ([int]$rule.FileSystemRights -band 0x500D0156) -and
            -not ([int]$rule.PropagationFlags -band 2) -and [string]$rule.IdentityReference -notin $trusted) {
            $Failures.Add("$Path can be changed by $($rule.IdentityReference)")
        }
    }
}

if ([string]::IsNullOrWhiteSpace($ComputerName) -or $ComputerName -match '[\\/:]') {
    Write-Host "FAIL: a valid local computer name is required."
    exit 1
}

$sealedDir = Join-Path $BaseRoot "zone_b\sealed_vault"
$targets = @(
    @{ Path = (Join-Path $BaseRoot "zone_a"); Owner = "quant_dev" },
    @{ Path = (Join-Path $BaseRoot "zone_b"); Owner = "quant_eval" },
    @{ Path = (Join-Path $BaseRoot "zone_c"); Owner = "wq_user" },
    @{ Path = $sealedDir; Owner = "quant_eval"; Child = $true }
)
$failures = New-Object System.Collections.Generic.List[string]

foreach ($dir in @((Split-Path -Parent $BaseRoot), $BaseRoot)) {
    if ($dir -eq [System.IO.Path]::GetPathRoot($dir)) { continue }
    try { Test-BaseAcl -Path $dir -Failures $failures } catch {
        $failures.Add("unable to verify ${dir}: $($_.Exception.Message)")
    }
}

foreach ($target in $targets) {
    $dir = $target.Path
    try {
        if (-not (Test-Path -LiteralPath $dir -PathType Container)) {
            $failures.Add("missing or not a directory: $dir")
            continue
        }
        Test-ZoneAcl -Path $dir -Owner $target.Owner -Root:(-not $target.Child) -RequireInheritable -Failures $failures
        if ($Recurse -and -not $target.Child) {
            foreach ($child in (Get-ChildItem -LiteralPath $dir -Recurse -Force)) {
                # The sealed directory is checked separately even without -Recurse.
                if ($child.FullName -eq $sealedDir) { continue }
                $leaf = -not $child.PSIsContainer
                Test-ZoneAcl -Path $child.FullName -Owner $target.Owner -IsFile:$leaf -Failures $failures
            }
        }
    } catch {
        $failures.Add("unable to verify $dir ACLs: $($_.Exception.Message)")
    }
}

if ($failures.Count -gt 0) {
    foreach ($f in $failures) { Write-Host "FAIL: $f" }
    exit 1
}
Write-Host "Zone ACL verification passed."
exit 0

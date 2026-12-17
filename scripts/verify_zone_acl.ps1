<#
.SYNOPSIS
  Verify NTFS ACL isolation between Zone A/B/C (read-only; runs icacls, changes nothing).
.DESCRIPTION
  Strict positive allowlist, fail-closed. Exit 0 only when every zone root (zone_a, zone_b,
  zone_c and the Zone B sealed vault) is an existing directory whose icacls output is fully
  parseable and consists of:
    - no inherited entries,
    - Allow SYSTEM:(OI)(CI)(F), Administrators:(OI)(CI)(F) and <owner>:(OI)(CI)(M), and
    - no other Allow principal (Everyone, other zone accounts, ...).
  Explicit Deny entries ((DENY) or (N)) for other principals are accepted.
  With -Recurse every child directory is also checked: no Allow principal outside the
  allowlist (inherited entries are accepted there). Any unreadable or unparseable result,
  a missing or non-directory target (including the sealed vault), exits 1.
#>
[CmdletBinding()]
param(
    [string]$BaseRoot = "C:\QuantResearchOS\zones",
    [string]$VaultRoot = "G:\QuantResearch_ZoneB_Vault",
    [switch]$Recurse
)

$ErrorActionPreference = "Stop"

function ConvertTo-AclEntries {
    param([string[]]$Lines, [string]$Dir)
    $entries = New-Object System.Collections.Generic.List[object]
    $unparsed = New-Object System.Collections.Generic.List[string]
    foreach ($line in $Lines) {
        if ($null -eq $line) { continue }
        $text = $line.Trim()
        if ($text.Length -eq 0) { continue }
        if ($text.StartsWith($Dir, [System.StringComparison]::OrdinalIgnoreCase)) {
            $text = $text.Substring($Dir.Length).Trim()
        }
        if ($text -match '^Successfully processed \d+ files; Failed processing 0 files$') { continue }
        if ($text -match '^(?<id>.+?):(?<flags>(?:\([^()]+\))+)$') {
            $tokens = @([regex]::Matches($Matches['flags'], '\(([^()]+)\)') |
                ForEach-Object { $_.Groups[1].Value.ToUpperInvariant() })
            $entries.Add([pscustomobject]@{
                Identity  = $Matches['id'].Trim()
                Tokens    = $tokens
                IsDeny    = (($tokens -contains "DENY") -or ($tokens -contains "N"))
                Inherited = ($tokens -contains "I")
                Raw       = $text
            })
        } else {
            $unparsed.Add($text)
        }
    }
    return [pscustomobject]@{ Entries = $entries; Unparsed = $unparsed }
}

function Get-PrincipalKind {
    param([string]$Identity, [string]$Owner)
    $name = $Identity.Trim()
    if ($name -ieq "NT AUTHORITY\SYSTEM" -or $name -ieq "SYSTEM") { return "SYSTEM" }
    if ($name -ieq "BUILTIN\Administrators" -or $name -ieq "Administrators") { return "ADMIN" }
    $domain = ""
    $short = $name
    $idx = $name.LastIndexOf("\")
    if ($idx -ge 0) {
        $domain = $name.Substring(0, $idx)
        $short = $name.Substring($idx + 1)
    }
    if ($short -ieq $Owner -and $domain -ine "BUILTIN" -and $domain -ine "NT AUTHORITY") {
        return "OWNER"
    }
    return "OTHER"
}

function Test-DirectoryAcl {
    param(
        [string]$Dir,
        [string]$Owner,
        [bool]$Strict,
        [System.Collections.Generic.List[string]]$Failures
    )
    $lines = @(& icacls $Dir)
    if ($LASTEXITCODE -ne 0) {
        $Failures.Add("icacls failed for $Dir")
        return
    }
    $parsed = ConvertTo-AclEntries -Lines $lines -Dir $Dir
    if ($parsed.Unparsed.Count -gt 0) {
        foreach ($u in $parsed.Unparsed) { $Failures.Add("$Dir has unverifiable icacls output: $u") }
        return
    }
    if ($parsed.Entries.Count -eq 0) {
        $Failures.Add("$Dir icacls output contains no ACL entries")
        return
    }
    $expected = @{
        SYSTEM = "CI,F,OI"
        ADMIN  = "CI,F,OI"
        OWNER  = "CI,M,OI"
    }
    $seen = @{}
    foreach ($entry in $parsed.Entries) {
        $kind = Get-PrincipalKind -Identity $entry.Identity -Owner $Owner
        if ($entry.IsDeny) {
            if ($kind -ne "OTHER") {
                $Failures.Add("$Dir denies a required principal: $($entry.Raw)")
            }
            if ($Strict -and $entry.Inherited) {
                $Failures.Add("$Dir has an inherited entry: $($entry.Raw)")
            }
            continue
        }
        if ($kind -eq "OTHER") {
            $Failures.Add("$Dir grants access to unexpected principal: $($entry.Raw)")
            continue
        }
        if (-not $Strict) { continue }
        if ($entry.Inherited) {
            $Failures.Add("$Dir has an inherited entry: $($entry.Raw)")
            continue
        }
        $actual = (@($entry.Tokens | Sort-Object) -join ",")
        if ($actual -ne $expected[$kind]) {
            $Failures.Add("$Dir grant for $kind has unexpected rights/flags: $($entry.Raw)")
            continue
        }
        $seen[$kind] = $true
    }
    if ($Strict) {
        foreach ($kind in @("SYSTEM", "ADMIN", "OWNER")) {
            if (-not $seen.ContainsKey($kind)) {
                $Failures.Add("$Dir is missing the required $kind grant (owner account: $Owner)")
            }
        }
    }
}

$targets = @(
    @{ Dir = (Join-Path $BaseRoot "zone_a"); Owner = "quant_dev" },
    @{ Dir = (Join-Path $BaseRoot "zone_b"); Owner = "quant_eval" },
    @{ Dir = (Join-Path $BaseRoot "zone_c"); Owner = "wq_user" },
    @{ Dir = $VaultRoot; Owner = "quant_eval" }
)

$failures = New-Object System.Collections.Generic.List[string]

foreach ($target in $targets) {
    $dir = $target.Dir
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) {
        $failures.Add("missing or not a directory: $dir")
        continue
    }
    Test-DirectoryAcl -Dir $dir -Owner $target.Owner -Strict $true -Failures $failures
    if ($Recurse) {
        $children = @(Get-ChildItem -LiteralPath $dir -Directory -Recurse -Force)
        foreach ($child in $children) {
            Test-DirectoryAcl -Dir $child.FullName -Owner $target.Owner -Strict $false -Failures $failures
        }
    }
}

if ($failures.Count -gt 0) {
    foreach ($f in $failures) { Write-Host "FAIL: $f" }
    exit 1
}
Write-Host "Zone ACL verification passed."
exit 0

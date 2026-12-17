<#
.SYNOPSIS
  Verify NTFS ACL isolation between Zone A/B/C (read-only; runs icacls, changes nothing).
.DESCRIPTION
  Exit 0 when no forbidden cross-zone grant is found, 1 otherwise.
  zone_a must not grant quant_eval/wq_user; zone_b (and the sealed vault) must not grant
  quant_dev/wq_user; zone_c must not grant quant_dev.
#>
[CmdletBinding()]
param(
    [string]$BaseRoot = "C:\QuantResearchOS\zones",
    [string]$VaultRoot = "G:\QuantResearch_ZoneB_Vault"
)

$ErrorActionPreference = "Stop"

$checks = @(
    @{ Dir = (Join-Path $BaseRoot "zone_a"); Forbidden = @("quant_eval", "wq_user"); Required = $true },
    @{ Dir = (Join-Path $BaseRoot "zone_b"); Forbidden = @("quant_dev", "wq_user"); Required = $true },
    @{ Dir = (Join-Path $BaseRoot "zone_c"); Forbidden = @("quant_dev"); Required = $true },
    @{ Dir = $VaultRoot; Forbidden = @("quant_dev", "wq_user"); Required = $false }
)

$failures = New-Object System.Collections.Generic.List[string]

foreach ($check in $checks) {
    $dir = $check.Dir
    if (-not (Test-Path -LiteralPath $dir)) {
        if ($check.Required) {
            $failures.Add("missing directory: $dir")
        } else {
            Write-Warning "optional directory not present, skipped: $dir"
        }
        continue
    }
    $lines = & icacls $dir
    if ($LASTEXITCODE -ne 0) {
        $failures.Add("icacls failed for $dir")
        continue
    }
    foreach ($account in $check.Forbidden) {
        $pattern = "(^|[\\\s])" + [regex]::Escape($account) + ":"
        foreach ($line in $lines) {
            if ($line -match $pattern -and $line -notmatch "\(DENY\)") {
                $failures.Add("$dir grants access to ${account}: $($line.Trim())")
            }
        }
    }
}

if ($failures.Count -gt 0) {
    foreach ($f in $failures) { Write-Host "FAIL: $f" }
    exit 1
}
Write-Host "Zone ACL verification passed."
exit 0

[CmdletBinding()]
param()

# This script prepares zone directories and prints setup commands; it does not run rclone OAuth.

$ErrorActionPreference = 'Stop'
$rclone = Get-Command rclone -ErrorAction SilentlyContinue
if ($null -eq $rclone) {
    throw 'rclone is required. Install with: winget install Rclone.Rclone'
}

$zoneRoots = @{
    ZONE_A = 'C:/QuantResearchOS/zones/zone_a'
    ZONE_B = 'C:/QuantResearchOS/zones/zone_b'
    ZONE_C = 'C:/QuantResearchOS/zones/zone_c'
}
foreach ($zone in $zoneRoots.Keys) {
    $zonePath = $zoneRoots[$zone]
    New-Item -ItemType Directory -Force -Path $zonePath | Out-Null
    Write-Host "Configure $zone with: rclone config --config $zonePath/rclone_$($zone.ToLower()).conf"
}

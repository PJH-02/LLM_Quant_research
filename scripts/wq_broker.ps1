#requires -Version 5.1
#requires -RunAsAdministrator
# Start only from a separately trusted, administrator-controlled bootstrap.
[Environment]::SetEnvironmentVariable('PSModulePath','C:\Windows\System32\WindowsPowerShell\v1.0\Modules','Process')
Set-StrictMode -Version Latest
# The window would close with the message otherwise.
trap { Write-Host "$_"; [void](Read-Host 'Press Enter to close'); exit 1 }
$ErrorActionPreference = 'Stop'
$base = 'C:\Program Files\WQBroker'
$system = 'C:\Windows\System32'
if ($PSScriptRoot -ne $base -or -not [Environment]::Is64BitProcess -or
    $PSVersionTable.PSEdition -ne 'Desktop' -or [Console]::IsInputRedirected -or
    [Console]::IsOutputRedirected -or [Console]::IsErrorRedirected) {
    throw 'Use a private, elevated, 64-bit Windows PowerShell 5.1 console in the trusted bootstrap.'
}

# Dedicated -NoProfile window. No executable discovery through the inherited environment.
[Environment]::CurrentDirectory = $system
Set-Location -LiteralPath $system
foreach ($key in @([Environment]::GetEnvironmentVariables().Keys)) {
    if ($key -notin @('SystemRoot', 'windir', 'SystemDrive', 'PSModulePath')) {
        [Environment]::SetEnvironmentVariable($key, $null, 'Process')
    }
}
$env:SystemRoot = 'C:\Windows'
$env:windir = $env:SystemRoot
$env:SystemDrive = 'C:'
$env:PATH = $system
$env:ComSpec = "$system\cmd.exe"
$env:PSModulePath = "$PSHOME\Modules"
$env:PYTHONUTF8 = '1'
$env:OMP_NUM_THREADS = '2'
$env:POLARS_MAX_THREADS = '4'

# The launcher itself must already be trusted before PowerShell reads it.
$trusted = @('S-1-5-18', 'S-1-5-32-544',
    'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
function Assert-BrokerProtection([string]$Path, [string]$ZoneWriter = '') {
    $attributes = [IO.File]::GetAttributes($Path)
    if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Redirected path $Path" }
    if ($attributes -band [IO.FileAttributes]::Directory) {
        $acl = [IO.Directory]::GetAccessControl($Path)
    } else {
        $acl = [IO.File]::GetAccessControl($Path)
    }
    $sid = [Security.Principal.SecurityIdentifier]
    if ($acl.GetOwner($sid).Value -notin $trusted) { throw "Untrusted owner of $Path" }
    $rules = $acl.GetAccessRules($true, $true, $sid)
    if (-not $rules.Count) { throw "Missing permissions for $Path" }
    foreach ($rule in $rules) {
        if (($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -eq 0 -and
            $rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $trusted -and
            $rule.IdentityReference.Value -ne $ZoneWriter -and
            ([int]$rule.FileSystemRights -band 0x500D0156)) {
            if ($Path -eq "$base\inbox" -and $rule.IdentityReference.Value -eq $owner -and
                ([int]$rule.FileSystemRights -band 0x500D0156) -eq 2) { continue }
            throw "Untrusted write permission on $Path"
        }
    }
}
foreach ($path in @('C:\Program Files', $base, "$base\wq_broker.ps1", "$base\wq_broker.py",
                     "$base\uv.exe", "$base\project.objects", "$base\genomic.objects", "$base\approved.json")) {
    Assert-BrokerProtection $path
}
$version = (ConvertFrom-Json -InputObject ([IO.File]::ReadAllText("$base\approved.json"))).release
if ($version -cnotmatch '\Arelease-[0-9a-f]{32}\z') { throw 'Invalid release name' }
$release = "$base\$version"
$python = "$release\python\tools\python.exe"
foreach ($path in @($release, "$release\python", "$release\python\tools", $python,
                    "$release\python\tools\Lib", "$release\python\tools\DLLs",
                    "$release\python\tools\python312.dll")) {
    Assert-BrokerProtection $path
}

# Match Protect-ZoneBase and Set-ZoneAcl. Only the dedicated Zone C principal
# may additionally modify Zone C, never its ancestors or broker code.
Assert-BrokerProtection 'C:\QuantResearchOS'
Assert-BrokerProtection 'C:\QuantResearchOS\zones'
$zoneUser = [Security.Principal.NTAccount]::new([Environment]::MachineName, 'wq_user')
$zoneSid = $zoneUser.Translate([Security.Principal.SecurityIdentifier]).Value
Assert-BrokerProtection 'C:\QuantResearchOS\zones\zone_c' $zoneSid
$owner = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
Assert-BrokerProtection "$base\inbox"
Assert-BrokerProtection "$base\outbox"
# Explicit OWNER RIGHTS suppress the default implicit owner WRITE_DAC.
$private = 'O:BAG:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;RC;;;OW)'
function New-BrokerDirectory([string]$Path, [string]$Rules) {
    $security = New-Object System.Security.AccessControl.DirectorySecurity
    $security.SetSecurityDescriptorSddlForm($private + $Rules)
    if ([IO.Directory]::Exists($Path)) { throw "Directory already exists at $Path" }
    [void][IO.Directory]::CreateDirectory($Path, $security)
}

$state = "$base\state"
if (-not [IO.Directory]::Exists($state)) { New-BrokerDirectory $state '' }
Assert-BrokerProtection $state
$run = "$base\run-$([Guid]::NewGuid().ToString('N'))"
New-BrokerDirectory $run ''
New-BrokerDirectory "$run\temp" ''
$env:TEMP = "$run\temp"
$env:TMP = $env:TEMP
$env:USERPROFILE = $run
$env:HOME = $run
$env:LOCALAPPDATA = $run
$env:APPDATA = $run
$env:UV_CACHE_DIR = "$run\cache"
$env:UV_PYTHON_DOWNLOADS = 'never'
$env:UV_PYTHON_PREFERENCE = 'only-system'
[Environment]::CurrentDirectory = $run
Set-Location -LiteralPath $run
& $python -I -S -B -X utf8 "$base\wq_broker.py" start $run
if ($LASTEXITCODE -ne 0) { throw "Broker exited with code $LASTEXITCODE" }
[void](Read-Host 'Press Enter to close')

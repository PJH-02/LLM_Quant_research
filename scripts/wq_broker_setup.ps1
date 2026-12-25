#requires -Version 5.1
#requires -RunAsAdministrator
# TRUST: This setup script is executed directly from the writable checkout.
# Verify this script independently BEFORE starting it elevated. It cannot verify itself.
param(
    [Parameter(Mandatory)][string]$Source,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{40}$')][string]$Project,
    [Parameter(Mandatory)][ValidateSet('2f57dd234a665e372237439860b7d8b650cf51c5')][string]$Genomic
)
[Environment]::SetEnvironmentVariable('PSModulePath','C:\Windows\System32\WindowsPowerShell\v1.0\Modules','Process')
Set-StrictMode -Version Latest
# The window would close with the message otherwise.
trap { Write-Host "$_"; [void](Read-Host 'Press Enter to close'); exit 1 }
$ErrorActionPreference = 'Stop'
$base = 'C:\Program Files\WQBroker'
$pythonSha256 = '0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8'
$brokerSha256 = 'db37786549616272f3377d392a89110c1884900bf8d995d54b1ea49586aa1c94'
if ($PSVersionTable.PSEdition -ne 'Desktop' -or -not [Environment]::Is64BitProcess -or
    [Console]::IsInputRedirected -or [Console]::IsOutputRedirected) {
    throw 'Use a private elevated 64-bit Windows PowerShell 5.1 window with -NoProfile.'
}
if ($Source -notmatch '^[Cc]:\\' -or $Source.Substring(2).Contains(':')) {
    throw 'Expected an absolute local staging directory on C:.'
}
$Source = [IO.Path]::GetFullPath($Source)
$Project = $Project.ToLowerInvariant()
$Genomic = $Genomic.ToLowerInvariant()
$system = 'C:\Windows\System32'
[Environment]::CurrentDirectory = $system
Set-Location -LiteralPath $system
foreach ($key in @([Environment]::GetEnvironmentVariables().Keys)) {
    if ($key -notin @('SystemRoot','windir','SystemDrive','PSModulePath')) {
        [Environment]::SetEnvironmentVariable($key, $null, 'Process')
    }
}
$env:SystemRoot = 'C:\Windows'
$env:windir = $env:SystemRoot
$env:SystemDrive = 'C:'
$env:PATH = $system
$env:PSModulePath = "$PSHOME\Modules"
$env:PYTHONUTF8 = '1'
$env:OMP_NUM_THREADS = '2'
$env:POLARS_MAX_THREADS = '4'

function Assert-SetupPath([string]$Path) {
    $attributes = [IO.File]::GetAttributes($Path)
    if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Redirected path $Path" }
    if ($attributes -band [IO.FileAttributes]::Directory) {
        $acl = [IO.Directory]::GetAccessControl($Path)
    } else {
        $acl = [IO.File]::GetAccessControl($Path)
    }
    $trusted = @('S-1-5-18','S-1-5-32-544',
        'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    $sid = [Security.Principal.SecurityIdentifier]
    if ($acl.GetOwner($sid).Value -notin $trusted) { throw "Untrusted owner of $Path" }
    $rules = $acl.GetAccessRules($true,$true,$sid)
    if (-not $rules.Count) { throw "Missing ACL on $Path" }
    foreach ($rule in $rules) {
        if (($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -eq 0 -and
            $rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $trusted -and
            ([int]$rule.FileSystemRights -band 0x500D0156)) {
            throw "Untrusted write permission on $Path"
        }
    }
}

function New-SetupDirectory([string]$Path, [string]$Rules = '') {
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;RC;;;OW)' + $Rules)
    if ([IO.Directory]::Exists($Path)) { throw 'Unexpected existing directory' }
    [void][IO.Directory]::CreateDirectory($Path,$acl)
    if (-not $Rules) { Assert-SetupPath $Path }
}

function New-BrokerShortcut([string]$Folder, [string]$Launcher) {
    $path = "$Folder\WQ Broker.lnk"
    $temp = "$Folder\$([Guid]::NewGuid().ToString('N')).lnk"
    # WScript.Shell by class id. COM ignores per-user classes in an elevated process.
    $class = [Type]::GetTypeFromCLSID([Guid]'72C24DD5-D70A-438B-8A42-98424B88AFB8')
    $shell = [Activator]::CreateInstance($class)
    $shortcut = $shell.CreateShortcut($temp)
    $shortcut.TargetPath = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    $shortcut.WorkingDirectory = 'C:\Windows\System32'
    $shortcut.Arguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "' + $Launcher + '"'
    $shortcut.Save()
    # ShellLinkHeader.LinkFlags at 0x14, RunAsUser bit 13.
    $data = [IO.File]::ReadAllBytes($temp)
    if ([BitConverter]::ToUInt32($data,0) -ne 0x4C) { throw 'Unexpected shell link format' }
    $data[0x15] = $data[0x15] -bor 0x20
    [IO.File]::WriteAllBytes($temp,$data)
    if ([IO.File]::Exists($path)) {
        Assert-SetupPath $path
        $backup = $temp + '.prev'
        [IO.File]::Replace($temp,$path,$backup)
        [IO.File]::Delete($backup)
    } else {
        [IO.File]::Move($temp,$path)
    }
}

# Read the raw commit itself. No Git command, local configuration, hooks, or external metadata.
function Show-SetupCommit([string]$Name, [string]$Expected) {
    $file = [IO.File]::OpenRead("$Source\$Name.objects")
    try {
        $reader = New-Object IO.BinaryReader($file)
        $length = [Net.IPAddress]::NetworkToHostOrder($reader.ReadInt32())
        if ($length -lt 1 -or $length -gt 1MB) { throw 'Invalid commit size' }
        $data = $reader.ReadBytes($length)
        if ($data.Length -ne $length) { throw 'Truncated commit' }
        $header = [Text.Encoding]::ASCII.GetBytes("commit $length"+[char]0)
        $hash = [Security.Cryptography.SHA1]::Create()
        try { $actual = [BitConverter]::ToString($hash.ComputeHash([byte[]]($header + $data))).Replace('-','') }
        finally { $hash.Dispose() }
        if ($actual -ne $Expected) { throw "$Name commit mismatch" }
        $parts = [Text.Encoding]::UTF8.GetString($data) -split "\n\n", 2
        if ($parts.Count -ne 2 -or $parts[0] -notmatch '(?m)^committer .* (\d+) [+-]\d{4}$') {
            throw 'Invalid commit metadata'
        }
        $date = [DateTimeOffset]::FromUnixTimeSeconds([long]$Matches[1]).UtcDateTime.ToString('u')
        $subject = ($parts[1] -split "\n", 2)[0] -replace '[\p{C}\p{Zl}\p{Zp}]','?'
        Write-Host "$Name $Expected $date"
        Write-Host $subject.Substring(0,[Math]::Min(240,$subject.Length))
    } finally { $file.Dispose() }
}

function Expand-BrokerPython([string]$Folder) {
    $package = "$Folder\python.nupkg"
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $actual = [BitConverter]::ToString($hash.ComputeHash([IO.File]::ReadAllBytes($package))).Replace('-','') }
    finally { $hash.Dispose() }
    if ($actual -ne $pythonSha256) { throw 'Python package hash mismatch.' }
    [void][Reflection.Assembly]::Load('System.IO.Compression.FileSystem, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089')
    [IO.Compression.ZipFile]::ExtractToDirectory($package, "$Folder\python")
    [IO.File]::Delete($package)
}
Assert-SetupPath 'C:\Program Files'
if ([IO.Directory]::Exists($base)) {
    Assert-SetupPath $base
    if ([IO.Directory]::GetAccessControl($base).GetOwner([Security.Principal.SecurityIdentifier]).Value -ne 'S-1-5-32-544') {
        throw 'Existing WQBroker must be owned by Administrators.'
    }
}
for ($dir = [IO.DirectoryInfo]$Source; $null -ne $dir; $dir = $dir.Parent) {
    if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Redirected source' }
}
$inputs = @('project.objects','genomic.objects','uv.whl','wq_broker.py','python.nupkg')
foreach ($name in $inputs) {
    if ([IO.File]::GetAttributes("$Source\$name") -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Redirected input'
    }
}
Write-Host 'Trust boundary: you started this setup script from your writable checkout.'
Show-SetupCommit 'project' $Project
Show-SetupCommit 'genomic' $Genomic
Write-Host 'uv 0.11.2 win_amd64 wheel from PyPI, SHA-256 pinned in the verified module.'
Write-Host 'Private Python 3.12.10 x64 from NuGet. Existing Python installations are unchanged.'
if ((Read-Host 'Confirm both reviewed IDs and replace the broker, keeping state and old runs? [y/N]') -cne 'y') {
    Write-Host 'Cancelled without writing.'
    return
}

$owner = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
# Explorer must list this one folder to reach the shortcut. Nothing inside inherits it.
if (-not [IO.Directory]::Exists($base)) { New-SetupDirectory $base "(A;;FRFX;;;$owner)" }
Assert-SetupPath $base
$state = "$base\state"
if (-not [IO.Directory]::Exists($state)) { New-SetupDirectory $state }
Assert-SetupPath $state
$lock = [IO.File]::Open("$state\broker.lock", 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $stage = "$base\release-$([Guid]::NewGuid().ToString('N'))"
    New-SetupDirectory $stage
    foreach ($name in $inputs) {
        $src = [IO.File]::OpenRead("$Source\$name")
        try {
            if ($src.Length -gt 256MB) { throw 'Input too large' }
            $dst = [IO.File]::Open("$stage\$name", 'CreateNew', 'Write', 'None')
            try { $src.CopyTo($dst) } finally { $dst.Dispose() }
        } finally { $src.Dispose() }
    }
    # Authenticate the verifier before its first instruction, then verify it
    # again as a blob in the approved project tree along with the launcher.
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $actual = [BitConverter]::ToString($hash.ComputeHash([IO.File]::ReadAllBytes("$stage\wq_broker.py"))).Replace('-','') }
    finally { $hash.Dispose() }
    if ($actual -ne $brokerSha256) { throw 'Verifier mismatch. Use setup from the selected commit.' }
    $env:TEMP = $stage
    $env:TMP = $stage
    $env:USERPROFILE = $stage
    $env:HOME = $stage
    $env:LOCALAPPDATA = $stage
    $env:APPDATA = $stage
    $env:UV_PYTHON_PREFERENCE = 'only-system'
    $env:UV_PYTHON_DOWNLOADS = 'never'
    $env:UV_CACHE_DIR = "$stage\cache"
    [Environment]::CurrentDirectory = $base
    Set-Location -LiteralPath $base
    Expand-BrokerPython $stage
    $python = "$stage\python\tools\python.exe"
    Assert-SetupPath $python
    & $python -I -S -B -X utf8 "$stage\wq_broker.py" publish $Project $Genomic
    if ($LASTEXITCODE -ne 0) { throw 'Verification or update failed. Repeat setup before starting.' }
    foreach ($name in @('Start','outbox')) {
        if (-not [IO.Directory]::Exists("$base\$name")) {
            New-SetupDirectory "$base\$name" "(A;OICI;FRFX;;;$owner)"
        }
        Assert-SetupPath "$base\$name"
    }
    if (-not [IO.Directory]::Exists("$base\inbox")) {
        New-SetupDirectory "$base\inbox" "(A;;0x1200ab;;;$owner)(A;OIIO;0x1301bf;;;$owner)"
    }
    New-BrokerShortcut "$base\Start" "$base\wq_broker.ps1"
    # Each release holds its own Python and packages, about 0.4 GB.
    $old = @([IO.Directory]::GetDirectories($base, 'release-*') | Where-Object {
        $_ -cmatch '\\release-[0-9a-f]{32}\z' -and $_ -ne $stage })
    if ($old.Count) {
        $old | ForEach-Object { Write-Host $_ }
        if ((Read-Host 'Delete these replaced releases? Usage, IDs and results stay. [y/N]') -ceq 'y') {
            foreach ($folder in $old) { [IO.Directory]::Delete($folder, $true) }
        }
    }
    Write-Host "Ready. Open $base\Start and double-click WQ Broker."
    [void](Read-Host 'Press Enter to close')
} finally { $lock.Dispose() }

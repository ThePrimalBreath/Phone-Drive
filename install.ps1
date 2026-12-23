<#
Installs Phone Drive for the current Windows user. Run "Install.bat", or:
  powershell -ExecutionPolicy Bypass -File install.ps1 [-Letter P] [-Port 8765] [-Device SERIAL] [-Adb PATH]
Everything it does is undone by uninstall.ps1. Part of Phone Drive by Primal Breath, GPL-3.0.
#>
param(
    [ValidatePattern('^[D-Zd-z]?$')][string]$Letter = '',
    [ValidateRange(1024, 65000)][int]$Port = 8765,
    [string]$Device = '',
    [string]$Adb = '',
    [string]$Dest = "$env:LOCALAPPDATA\PhoneDrive"
)
$ErrorActionPreference = 'Stop'
$KeyFile = '/data/local/tmp/.phone_drive_key'
$Service = 'HKLM:\SYSTEM\CurrentControlSet\Services\WebClient'
# Tests set this to a folder, so they never touch the real shortcuts, settings or drives.
$Test = $env:PHONE_DRIVE_TEST

function Stop-Install($text) { Write-Host "`n$text" -ForegroundColor Red; exit 1 }
function Invoke-Tool($exe, [string[]]$arguments) {
    $ErrorActionPreference = 'Continue'  # these tools write harmless notes to the error stream
    (& $exe @arguments 2>$null | Out-String).Trim()
}
function Get-Folder($name) {
    if ($Test) { $f = Join-Path $Test $name; [void](New-Item -ItemType Directory -Force $f); $f }
    else { [Environment]::GetFolderPath($name) }
}

Write-Host 'Phone Drive installer' -ForegroundColor Green

# --- What it needs ---
if (-not $Test -and -not (Test-Path -LiteralPath $Service)) {
    Stop-Install "This Windows does not have the WebClient service, which Phone Drive needs."
}
$python = $null
$places = @()
$launcher = Get-Command py.exe -ErrorAction SilentlyContinue
if ($launcher) { $places += Invoke-Tool $launcher.Source @('-3', '-c', 'import sys;print(sys.executable)') }
$places += Get-Command python.exe -All -ErrorAction SilentlyContinue | ForEach-Object Source
$places += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue |
    ForEach-Object FullName
foreach ($place in $places) {
    # The Microsoft Store copy keeps its files in a private place, so it cannot be used here.
    if (-not $place -or $place -match '\\WindowsApps\\' -or -not (Test-Path -LiteralPath $place)) { continue }
    $ok = Invoke-Tool $place @('-c', 'import sys;print(sys.version_info[:2] >= (3, 11))')
    if ($ok -eq 'True' -and (Test-Path -LiteralPath (Join-Path (Split-Path $place) 'pythonw.exe'))) { $python = $place; break }
}
if (-not $python) {
    Stop-Install "Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/ (not the Microsoft Store), then run this again."
}
if (-not $Adb) { $Adb = Get-Command adb.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source }
if (-not $Adb -or -not (Test-Path -LiteralPath $Adb)) {
    Stop-Install "adb was not found. Get 'SDK Platform-Tools for Windows' from https://developer.android.com/tools/releases/platform-tools, unzip it somewhere permanent, then run:`n  powershell -ExecutionPolicy Bypass -File install.ps1 -Adb C:\path\to\adb.exe"
}
$Adb = (Resolve-Path -LiteralPath $Adb).ProviderPath
Write-Host "Python: $python`nadb:    $Adb"

# --- Which phone ---
$phones = [ordered]@{}
foreach ($line in (Invoke-Tool $Adb @('devices')) -split "`r?`n") {
    $name, $state = $line -split "`t"
    if (-not $state) { continue }
    if ($state.Trim() -ne 'device') { Write-Host "Skipping $name, adb says it is $($state.Trim())"; continue }
    $serial = Invoke-Tool $Adb @('-s', $name, 'shell', 'getprop ro.serialno')
    if ($serial -notmatch '^[A-Za-z0-9._:-]+$' -or ($Device -and $serial -ne $Device)) { continue }
    if (-not $phones.Contains($serial)) {
        $model = Invoke-Tool $Adb @('-s', $name, 'shell', 'getprop ro.product.model')
        $phones[$serial] = @{ Name = $name; Model = $model }
    }
}
if (-not $phones.Count) {
    Stop-Install "No phone found. Turn on USB debugging or Wireless debugging, pair the phone with this PC, accept the question on its screen, then run this again."
}
$serials = @($phones.Keys)
$pick = 0
if ($serials.Count -gt 1) {
    for ($i = 0; $i -lt $serials.Count; $i++) { Write-Host "$($i + 1). $($phones[$serials[$i]].Model) ($($serials[$i]))" }
    $answer = Read-Host 'Which phone?'
    if ($answer -notmatch '^\d+$' -or [int]$answer -lt 1 -or [int]$answer -gt $serials.Count) { Stop-Install 'Cancelled.' }
    $pick = [int]$answer - 1
}
$Device = $serials[$pick]
$phone = $phones[$Device]
Write-Host "Phone:  $($phone.Model)"

# --- Stop an older install in the same place, and keep the Windows settings it saved ---
$script = Join-Path $Dest 'phone_drive.py'
$configFile = Join-Path $Dest 'config.json'
$old = $null
if (Test-Path -LiteralPath $configFile) { $old = Get-Content -LiteralPath $configFile -Raw -Encoding UTF8 | ConvertFrom-Json }
if ($old -and -not $Test) {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains("`"$script`"") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    $drive = Get-CimInstance Win32_NetworkConnection |
        Where-Object { $_.LocalName -and $_.RemoteName -eq "\\127.0.0.1@$($old.port)\$($old.secret)" }
    if ($drive) { [void](Invoke-Tool 'net.exe' @('use', $drive.LocalName, '/delete', '/y')) }
    if (-not $Letter) { $Letter = $old.letter }
    Start-Sleep 1
}

# --- A free drive letter and port ---
$used = @([IO.DriveInfo]::GetDrives() | ForEach-Object { $_.Name.Substring(0, 1) })
if ($Letter) {
    $Letter = $Letter.ToUpper()
    if ($used -contains $Letter) { Stop-Install "$($Letter): is already in use. Run this again with another letter, such as -Letter R" }
} else {
    $Letter = 'P', 'Q', 'R', 'S', 'T', 'U', 'V', 'W' | Where-Object { $used -notcontains $_ } | Select-Object -First 1
    if (-not $Letter) { Stop-Install 'No free drive letter was found. Choose one with -Letter.' }
}
$busy = @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | ForEach-Object Port)
while ($busy -contains $Port) { $Port++ }

# --- A key on the phone, so nothing else on the network can pose as it ---
$secret = [guid]::NewGuid().ToString('N')
$key = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$back = Invoke-Tool $Adb @('-s', $phone.Name, 'shell', "umask 077; rm -f $KeyFile; echo $key > $KeyFile; cat $KeyFile")
if ($back -ne $key) { Stop-Install "The phone did not store its key. Nothing was installed. Check the connection and run this again." }

# --- Windows limits: 50 MB per file and about 3,600 files per folder unless raised ---
$limits = [ordered]@{}
if ($old -and $old.old_limits) { $old.old_limits.PSObject.Properties | ForEach-Object { $limits[$_.Name] = $_.Value } }
$wanted = [ordered]@{ FileSizeLimitInBytes = 4294967295; FileAttributesLimitInBytes = 20000000 }
$now = Get-ItemProperty "$Service\Parameters" -ErrorAction SilentlyContinue
$change = @()
foreach ($name in $wanted.Keys) {
    $value = [int64]$now.$name
    if ($value -lt 0) { $value += 4294967296 }
    if ($value -lt $wanted[$name]) {
        if (-not $limits.Contains($name)) { $limits[$name] = $value }
        $change += "Set-ItemProperty '$Service\Parameters' $name -Type DWord -Value ([BitConverter]::ToInt32([BitConverter]::GetBytes([uint32]$($wanted[$name])), 0))"
    }
}
$disabled = (Get-ItemProperty $Service -ErrorAction SilentlyContinue).Start -eq 4
if ($disabled) {
    if (-not $limits.Contains('Start')) { $limits['Start'] = 4 }
    $change += "Set-ItemProperty '$Service' Start -Type DWord -Value 3"
}
if ($Test) { $change = @(); $limits.Clear() }

# --- Files, settings and shortcuts ---
[void](New-Item -ItemType Directory -Force $Dest)
$from = Join-Path $PSScriptRoot 'app'
Copy-Item -LiteralPath "$from\phone_drive.py", "$from\phone_copy.py", "$PSScriptRoot\uninstall.ps1", "$PSScriptRoot\Uninstall.bat", "$PSScriptRoot\LICENSE", "$PSScriptRoot\NOTICE.md" -Destination $Dest -Force
$config = [ordered]@{ device = $Device; adb = $Adb; port = $Port; letter = $Letter; secret = $secret; phone_key = $key; old_limits = $limits }
[IO.File]::WriteAllText($configFile, ($config | ConvertTo-Json))

$shell = New-Object -ComObject WScript.Shell
$copy = Join-Path $Dest 'phone_copy.py'
$windowless = Join-Path (Split-Path $python) 'pythonw.exe'
$links = @(
    @('Startup', 'Phone Drive.lnk', $windowless, "`"$script`"", 'Connects the phone as a drive'),
    @('SendTo', 'Phone.lnk', $python, "`"$copy`" --pause send", "Copies files to the phone's Download folder"),
    @('Programs', 'Copy big files from phone.lnk', $python, "`"$copy`" --pause get", 'Copies files over 4 GB from the phone')
)
foreach ($link in $links) {
    $path = Join-Path (Get-Folder $link[0]) $link[1]
    $item = $shell.CreateShortcut($path)
    if ((Test-Path -LiteralPath $path) -and $item.Arguments -notmatch 'phone_drive\.py|phone_copy\.py|send_to_phone\.ps1') {
        Write-Host "Left your own shortcut alone, so this one was not added: $path" -ForegroundColor Yellow
        continue
    }
    $item.TargetPath = $link[2]; $item.Arguments = $link[3]; $item.Description = $link[4]
    $item.WorkingDirectory = $Dest
    $item.Save()
}

if ($change) {
    Write-Host "`nWindows only allows 50 MB files and smaller folders on drives like this one."
    Write-Host 'Raising that needs administrator rights and briefly disconnects other web drives.'
    $change += 'Restart-Service WebClient -Force'
    $code = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes(($change -join "`n")))
    try {
        Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-EncodedCommand', $code
    } catch {
        Write-Host 'Skipped. Bigger files and folders will not work until you run this again and allow it.' -ForegroundColor Yellow
    }
}

if (-not $Test) {
    Start-Process $windowless -ArgumentList "`"$script`"" -WorkingDirectory $Dest
    for ($i = 0; $i -lt 30 -and -not (Test-Path -LiteralPath "$($Letter):\"); $i++) { Start-Sleep 1 }
    if (-not (Test-Path -LiteralPath "$($Letter):\")) {
        Stop-Install "Installed, but $($Letter): has not appeared yet. Look in $Dest\phone_drive.log for the reason."
    }
}
Write-Host "`nDone. Your phone is drive $($Letter): and will connect again when you sign in to Windows." -ForegroundColor Green
Write-Host 'Right-click a file and choose Send to > Phone to copy it to Download on the phone.'

<#
Removes Phone Drive and puts Windows' settings back. Files on the phone are not touched.
Part of Phone Drive by Primal Breath, GPL-3.0.
#>
param([string]$Dest = "$env:LOCALAPPDATA\PhoneDrive")
$ErrorActionPreference = 'Stop'
$Service = 'HKLM:\SYSTEM\CurrentControlSet\Services\WebClient'
$Test = $env:PHONE_DRIVE_TEST

function Invoke-Tool($exe, [string[]]$arguments) {
    $ErrorActionPreference = 'Continue'
    (& $exe @arguments 2>$null | Out-String).Trim()
}
function Get-Folder($name) { if ($Test) { Join-Path $Test $name } else { [Environment]::GetFolderPath($name) } }

$configFile = Join-Path $Dest 'config.json'
if (-not (Test-Path -LiteralPath $configFile)) { Write-Host "Phone Drive is not installed in $Dest"; exit 1 }
$config = Get-Content -LiteralPath $configFile -Raw -Encoding UTF8 | ConvertFrom-Json
$script = Join-Path $Dest 'phone_drive.py'

if (-not $Test) {
    $drive = Get-CimInstance Win32_NetworkConnection |
        Where-Object { $_.LocalName -and $_.RemoteName -eq "\\127.0.0.1@$($config.port)\$($config.secret)" }
    if ($drive) { [void](Invoke-Tool 'net.exe' @('use', $drive.LocalName, '/delete', '/y')) }
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains("`"$script`"") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\MountPoints2\##127.0.0.1@$($config.port)#$($config.secret)" -Recurse -ErrorAction SilentlyContinue
}

# Only shortcuts that point into this install
$shell = New-Object -ComObject WScript.Shell
foreach ($link in @('Startup', 'Phone Drive.lnk'), @('SendTo', 'Phone.lnk'), @('Programs', 'Copy big files from phone.lnk')) {
    $path = Join-Path (Get-Folder $link[0]) $link[1]
    if ((Test-Path -LiteralPath $path) -and $shell.CreateShortcut($path).Arguments.Contains("`"$Dest\")) { Remove-Item -LiteralPath $path }
}

# The key on the phone, if the phone is connected
if (Test-Path -LiteralPath $config.adb) {
    foreach ($line in (Invoke-Tool $config.adb @('devices')) -split "`r?`n") {
        $name, $state = $line -split "`t"
        if ($state -and $state.Trim() -eq 'device' -and ($name -eq $config.device -or $name.StartsWith("adb-$($config.device)-"))) {
            [void](Invoke-Tool $config.adb @('-s', $name, 'shell', 'rm -f /data/local/tmp/.phone_drive_key'))
        }
    }
}

# Windows limits, but only where they are still what the installer set
$ours = @{ FileSizeLimitInBytes = 4294967295; FileAttributesLimitInBytes = 20000000; Start = 3 }
$change = @()
if ($config.old_limits) {
    foreach ($item in $config.old_limits.PSObject.Properties) {
        if (-not $ours.ContainsKey($item.Name)) { continue }
        $place = if ($item.Name -eq 'Start') { $Service } else { "$Service\Parameters" }
        $value = [int64](Get-ItemProperty $place).($item.Name)
        if ($value -lt 0) { $value += 4294967296 }
        if ($value -eq $ours[$item.Name]) {
            $change += "Set-ItemProperty '$place' $($item.Name) -Type DWord -Value $([int64]$item.Value)"
        }
    }
}
if ($change -and -not $Test) {
    Write-Host "Putting Windows' own limits back. This needs administrator rights."
    $code = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes((($change + 'Restart-Service WebClient -Force') -join "`n")))
    try {
        Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-EncodedCommand', $code
    } catch {
        Write-Host 'Skipped, so the raised limits stay. They do no harm.' -ForegroundColor Yellow
    }
}

# Only files the installer or the drive made
foreach ($name in 'phone_drive.py', 'phone_copy.py', 'config.json', 'phone_drive.log', 'phone_drive.log.1', 'LICENSE', 'NOTICE.md', 'uninstall.ps1', 'Uninstall.bat') {
    Remove-Item -LiteralPath (Join-Path $Dest $name) -ErrorAction SilentlyContinue
}
Remove-Item -LiteralPath (Join-Path $Dest '__pycache__') -Recurse -ErrorAction SilentlyContinue
if (-not (Get-ChildItem -LiteralPath $Dest -Force)) { Remove-Item -LiteralPath $Dest -ErrorAction SilentlyContinue }
Write-Host 'Phone Drive is removed.' -ForegroundColor Green
Write-Host 'Your files are untouched. "Phone Drive Trash" is still on the phone, delete it there when you no longer need it.'

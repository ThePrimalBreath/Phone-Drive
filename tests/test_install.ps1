# Installs into a temporary folder with a pretend phone, checks it, and uninstalls again.
# Real shortcuts, Windows settings and drives are never touched.
$ErrorActionPreference = 'Continue'  # some checks make the installer fail on purpose
$root = Split-Path $PSScriptRoot
$box = Join-Path ([IO.Path]::GetTempPath()) "it's a [test] $([guid]::NewGuid().ToString('N').Substring(0, 8))"
[void][IO.Directory]::CreateDirectory($box)
$env:PHONE_DRIVE_TEST = "$box-home"
[void][IO.Directory]::CreateDirectory($env:PHONE_DRIVE_TEST)
$dest = "$box-home\Phone Drive"
$adb = "$box-home\adb.cmd"
$python = (& python -c 'import sys;print(sys.executable)')
[IO.File]::WriteAllText($adb, "@`"$python`" `"$PSScriptRoot\fake_adb.py`" %*`r`n")
$engine = (Get-Process -Id $PID).Path
$script:bad = 0
function Check($name, $ok) { if ($ok) { "ok   $name" } else { "FAIL $name"; $script:bad++ } }
function Run($file, [string[]]$more) {
    $out = & $engine -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$root\$file" -Dest $dest @more 2>&1 | Out-String
    @{ Code = $LASTEXITCODE; Out = $out }
}
"PowerShell $($PSVersionTable.PSVersion)"

$env:PHONES = ''
$r = Run 'install.ps1' @('-Adb', $adb)
Check 'no phone: explains and installs nothing' ($r.Code -eq 1 -and $r.Out -match 'No phone found' -and -not (Test-Path -LiteralPath $dest))
$env:PHONES = 'ABC=ABC=unauthorized'
$r = Run 'install.ps1' @('-Adb', $adb)
Check 'phone not allowed yet: says so' ($r.Code -eq 1 -and $r.Out -match 'unauthorized')
$r = Run 'install.ps1' @('-Adb', 'C:\nothing\adb.exe')
Check 'no adb: says where to get it' ($r.Code -eq 1 -and $r.Out -match 'platform-tools')
$env:PHONES = 'ABC=ABC=device'
$r = Run 'install.ps1' @('-Adb', $adb, '-Letter', 'C')
Check 'refuses the Windows drive letter' ($r.Code -ne 0 -and -not (Test-Path -LiteralPath $dest))
$env:KEY_FAILS = '1'
$r = Run 'install.ps1' @('-Adb', $adb)
Check 'phone does not store its key: installs nothing' ($r.Code -eq 1 -and -not (Test-Path -LiteralPath $dest))
$env:KEY_FAILS = ''

# The same phone by USB and wireless counts once
$env:PHONES = 'ABC=ABC=device,adb-ABC-xyz._adb-tls-connect._tcp=ABC=device,OLD=OLD=offline'
[void][IO.Directory]::CreateDirectory("$box-home\SendTo")
$shell = New-Object -ComObject WScript.Shell
$mine = $shell.CreateShortcut("$box-home\SendTo\Phone.lnk"); $mine.TargetPath = 'C:\Windows\notepad.exe'; $mine.Save()
$r = Run 'install.ps1' @('-Adb', $adb)
if ($r.Code) { $r.Out }
Check 'installs' ($r.Code -eq 0)
$config = [IO.File]::ReadAllText("$dest\config.json") | ConvertFrom-Json
Check 'saves the phone, address and key' ($config.device -eq 'ABC' -and $config.secret -match '^[0-9a-f]{32}$' -and $config.phone_key -match '^[0-9a-f]{64}$' -and $config.adb -eq $adb)
Check 'the phone has the same key' ([IO.File]::ReadAllText("$box-home\phone key") -eq $config.phone_key)
$start = $shell.CreateShortcut("$box-home\Startup\Phone Drive.lnk")
Check 'startup shortcut' ($start.TargetPath -match 'pythonw\.exe$' -and $start.Arguments -eq "`"$dest\phone_drive.py`"")
$mine = $shell.CreateShortcut("$box-home\SendTo\Phone.lnk")
Check 'leaves a shortcut of your own alone' ($mine.TargetPath -match 'notepad' -and $r.Out -match 'your own shortcut')
$help = & $python -B "$dest\phone_drive.py" --help | Out-String
Check 'the installed drive starts' ($help -match 'Phone Drive')
$first = $config.secret
$r = Run 'install.ps1' @('-Adb', $adb)
$config = [IO.File]::ReadAllText("$dest\config.json") | ConvertFrom-Json
Check 'installing again works and changes the secret' ($r.Code -eq 0 -and $config.secret -ne $first)

[IO.File]::WriteAllText("$dest\my notes.txt", 'keep')
$r = Run 'uninstall.ps1'
if ($r.Code) { $r.Out }
Check 'uninstalls' ($r.Code -eq 0 -and -not (Test-Path -LiteralPath "$dest\config.json") -and -not (Test-Path -LiteralPath "$dest\phone_drive.py"))
Check 'removes its own shortcuts only' (-not (Test-Path -LiteralPath "$box-home\Startup\Phone Drive.lnk") -and -not (Test-Path -LiteralPath "$box-home\Programs\Copy big files from phone.lnk") -and (Test-Path -LiteralPath "$box-home\SendTo\Phone.lnk"))
Check 'removes the key from the phone' (-not (Test-Path -LiteralPath "$box-home\phone key"))
Check 'keeps a file you added' (Test-Path -LiteralPath "$dest\my notes.txt")
Remove-Item -LiteralPath $box, "$box-home" -Recurse -Force
if ($script:bad) { "$($script:bad) failed"; exit 1 } else { 'all good' }

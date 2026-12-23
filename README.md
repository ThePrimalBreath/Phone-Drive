<div align="center">

<h1><img src="assets/header.png" alt="Phone Drive" width="820"></h1>

**Your Android phone as a normal drive letter in Windows, over Wi-Fi or USB**

[![Release](https://img.shields.io/github/v/release/ThePrimalBreath/Phone-Drive?style=flat-square&labelColor=1f092e&color=3f6e17)](https://github.com/ThePrimalBreath/Phone-Drive/releases/latest)
[![Build](https://img.shields.io/github/actions/workflow/status/ThePrimalBreath/Phone-Drive/build.yml?style=flat-square&labelColor=1f092e)](https://github.com/ThePrimalBreath/Phone-Drive/actions/workflows/build.yml)
[![Downloads](https://img.shields.io/github/downloads/ThePrimalBreath/Phone-Drive/total?style=flat-square&labelColor=1f092e&color=3f6e17)](https://github.com/ThePrimalBreath/Phone-Drive/releases)
[![License](https://img.shields.io/github/license/ThePrimalBreath/Phone-Drive?style=flat-square&labelColor=1f092e&color=3f6e17)](LICENSE)

</div>

Phone Drive gives your phone's storage its own letter in File Explorer, so you can open, copy, rename and delete files like on any other disk. It uses Android's own debugging connection (adb), so there is no app to install on the phone and no root needed.

> [!WARNING]
> This is an early release, tested with a simulated phone. Keep a backup of files you can't replace, and check a copy before you delete the original.

## Features

- **A real drive letter:** works in File Explorer and in programs that open and save files.
- **Deleted is not gone:** deleted and replaced files go to `Phone Drive Trash` on the phone.
- **Send to > Phone:** right-click any file to copy it to the phone's Download folder. It never replaces a file that is already there.
- **Files over 4 GB:** a separate tool copies them from the phone, carries on after a dropped connection and checks the copy matches exactly.
- **Private to you:** only reachable from your own PC, at a secret address, and the phone has to prove it is yours each time it connects.
- **Comes back by itself:** connects when you sign in to Windows and when the phone returns.

## Install

You need Windows 10 or 11, [Python 3.11 or newer](https://www.python.org/downloads/) (from python.org, not the Microsoft Store) and Android's [platform-tools](https://developer.android.com/tools/releases/platform-tools) (adb).

1. On the phone, turn on **Developer options**, then **USB debugging** or **Wireless debugging**, and pair it with your PC.
2. Download `phone-drive-v1.0.zip` from [Releases](https://github.com/ThePrimalBreath/Phone-Drive/releases/latest) and unzip it.
3. Double-click `Install.bat`. If it can't find adb, it tells you how to point to it.

The installer asks for administrator rights once, because Windows only allows 50 MB files and smaller folders on drives like this until that limit is raised. To choose the letter yourself, run `Install.bat -Letter R`.

## Usage

Open the new drive in File Explorer. For files over 4 GB, use **Copy big files from phone** in the Start menu.

If the drive is empty or slow to open, check that debugging is still on. The log is `%LOCALAPPDATA%\PhoneDrive\phone_drive.log` and never contains file names.

To remove it, run `Uninstall.bat` in `%LOCALAPPDATA%\PhoneDrive`. That also puts Windows' own limits back.

## Limitations

- Windows can't copy a single file over 4 GB through a drive like this, so use the Start menu tool.
- Files with characters Windows doesn't allow, such as `:` or `?`, can't be shown. A note in the folder lists them, because they are **not** included when you copy that folder.
- `Phone Drive Trash` is never emptied for you. Deleting something inside it is permanent.
- Android doesn't allow access to other apps' private folders in `Android/data`, so some may look empty.
- It relies on Windows' WebClient service, which Microsoft no longer develops and could remove one day.
- Programs already running under your own Windows account can use the drive, like any other drive.
- One phone at a time.

## Contributing

Bug reports and ideas are welcome through the [issue forms](https://github.com/ThePrimalBreath/Phone-Drive/issues/new/choose). Run the tests with `python -m unittest discover tests`. Changes are listed in the [CHANGELOG](CHANGELOG.md).

## License

Free to use with credit; derivative works must use the same license. [GPL-3.0](LICENSE) © Primal Breath, with an attribution term under section 7(b) set out in [NOTICE.md](NOTICE.md).

<div align="center">
<br>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/divider-dark.png">
  <img src="assets/divider-light.png" alt="" width="420">
</picture>
<br>
<a href="https://github.com/ThePrimalBreath">More from Primal Breath</a>
</div>

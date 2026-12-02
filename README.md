# SoundShare

Play your PC's sound on **two (or more) Bluetooth headphones at the same time** on Windows 10/11.

SoundShare captures everything Windows plays on the default output device and copies it live to
every other output you switch on, each with its own volume and latency offset.

## Install

Download **`SoundShare-Setup-<version>.exe`** from the
[latest release](https://github.com/GT-gowtham/SoundShare/releases/latest) and run it.
One file, no admin rights needed. It adds a Start menu entry, an optional desktop icon, and an
**Uninstall** entry in *Settings → Apps*.

> Until SoundShare is in the Microsoft Store, Windows SmartScreen may say "Windows protected your PC"
> because the installer is not code-signed yet. Click **More info → Run anyway**.

## How to use

1. Connect both Bluetooth headphones.
2. Pick one pair as the Windows sound output. Choose "Headphones", never "Hands-Free".
3. In SoundShare, switch on the other pair. Both now hear the same sound.
4. If one pair is a little ahead, raise its **Latency Offset** until they match.

Settings are saved in `%APPDATA%\SoundShare\config.json`.

## Build from source

Requirements: Windows 10/11, Python 3.12+, [Inno Setup 6](https://jrsoftware.org/isinfo.php)
(`winget install JRSoftware.InnoSetup`).

```powershell
.\build.ps1                 # creates .venv on first run, then builds dist\
```

| Output | What it is |
| --- | --- |
| `dist\SoundShare\` | The app folder (exe + runtime) |
| `dist\SoundShare-Setup-<ver>.exe` | Installer with uninstaller (Inno Setup) |
| `dist\SoundShare-<ver>.msix` | Microsoft Store package; the Store signs it on upload |

Before a Store upload, put your Partner Center identity (Name, Publisher, PublisherDisplayName) in
`packaging/msix/AppxManifest.xml`.

## Tech stack

Python 3 · CustomTkinter (UI) · SoundCard + Windows WASAPI loopback (audio) · NumPy · Pillow ·
PyInstaller · Inno Setup · MSIX (own packer: `packaging/pack_msix.py`).

## Project layout

```
soundshare.py                 the app: audio engine + UI
build.ps1                     builds app, installer, MSIX
requirements.txt
packaging/
  version_info.txt            publisher/version shown in the exe's Properties
  installer.iss               Inno Setup script (install + uninstall)
  make_assets.py              draws soundshare.ico and Store logos
  pack_msix.py                writes the .msix package
  msix/AppxManifest.xml       Store package identity
  msix/Assets/                Store logos
```

© 2026 GT Gowtham

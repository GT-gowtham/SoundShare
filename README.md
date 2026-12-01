# SoundShare

Play your PC's sound on **two (or more) Bluetooth headphones at the same time** on Windows.

SoundShare captures everything Windows plays on the default output device and copies it live to
every other output you switch on, each with its own volume and latency offset.

## Download & run

1. Download this repository (green **Code** button → **Download ZIP**) and unzip it.
2. Open the `SoundShare-exe` folder and double-click **`SoundShare.exe`**.
   Keep the whole folder together. The `.exe` needs the `_internal` folder next to it.

No installation or Python needed. Windows 10/11, 64-bit.

## How to use

1. Connect both Bluetooth headphones to your PC.
2. In Windows sound settings, pick one pair as the output. Everything plays there first.
3. In SoundShare, switch on the other pair. Done: both hear the same sound.
4. If one pair is a little ahead, raise its **Latency Offset** until they match.

Tips:
- Don't choose a "Hands-Free" device in Windows. It drops audio to phone-call quality.
- Settings are saved in `%APPDATA%\SoundShare\config.json`.

## Build from source

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe soundshare.py          # run
.\build.ps1                                         # rebuild SoundShare-exe\
```

Built with Python, [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) and
[SoundCard](https://github.com/bastibe/SoundCard) (WASAPI loopback).

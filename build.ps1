# Rebuilds SoundShare-exe\ from soundshare.py
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$ico = Join-Path $PSScriptRoot "soundshare.ico"
$work = Join-Path $env:TEMP "soundshare_build"
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --onedir --name SoundShare `
    --icon $ico --add-data "$ico;." --collect-data customtkinter --collect-data soundcard `
    --workpath $work --specpath $work --distpath "$work\dist" soundshare.py
if (Test-Path SoundShare-exe) { Remove-Item SoundShare-exe -Recurse -Force }
Move-Item "$work\dist\SoundShare" SoundShare-exe
Write-Host "Built SoundShare-exe\SoundShare.exe"

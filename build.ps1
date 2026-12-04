# Builds everything into dist\:
#   dist\SoundShare\                    the app (exe + _internal), used by both packages
#   dist\SoundShare-Setup-<ver>.exe     one-file installer with uninstaller (Inno Setup)
#   dist\SoundShare-<ver>.msix          Microsoft Store package (upload to Partner Center)
# Usage:  .\build.ps1            (first run: creates .venv and installs requirements)
param([string]$Version = "1.2.0")
# Native tools write progress to stderr; failures are caught via $LASTEXITCODE below.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    py -3 -m venv .venv
    & $py -m pip install --disable-pip-version-check -q -r requirements.txt
}
$dist = Join-Path $PSScriptRoot "dist"
$work = Join-Path $env:TEMP "soundshare_build"
if (Test-Path $dist) { Remove-Item $dist -Recurse -Force }

Write-Host "1/4 Icons and Store logos"
& $py packaging\make_assets.py

Write-Host "2/4 App (PyInstaller)"
$ico = Join-Path $PSScriptRoot "soundshare.ico"
& .\.venv\Scripts\pyinstaller.exe --noconfirm --clean --log-level WARN --windowed --onedir `
    --name SoundShare --icon $ico --add-data "$ico;." `
    --version-file (Join-Path $PSScriptRoot "packaging\version_info.txt") `
    --collect-data customtkinter --collect-data soundcard --collect-submodules pycaw `
    --hidden-import comtypes.stream --hidden-import winaudio `
    --workpath $work --specpath $work --distpath $dist soundshare.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

Write-Host "3/4 Installer (Inno Setup)"
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found: winget install JRSoftware.InnoSetup" }
& $iscc /Q "/DAppVersion=$Version" "/DSourceDir=$dist\SoundShare" "/DOutDir=$dist" packaging\installer.iss
if ($LASTEXITCODE) { throw "Inno Setup failed" }

Write-Host "4/4 Microsoft Store package (MSIX)"
$layout = Join-Path $work "msix"
if (Test-Path $layout) { Remove-Item $layout -Recurse -Force }
New-Item -ItemType Directory $layout | Out-Null
Copy-Item "$dist\SoundShare" "$layout\SoundShare" -Recurse
Copy-Item packaging\msix\Assets "$layout\Assets" -Recurse
(Get-Content packaging\msix\AppxManifest.xml -Raw) -replace '(<Identity[^>]*\sVersion=")[\d.]+"', "`${1}$Version.0`"" |
    Set-Content "$layout\AppxManifest.xml" -Encoding UTF8
# packaging\pack_msix.py writes the MSIX format directly (no Windows SDK needed)
& $py -I packaging\pack_msix.py $layout "$dist\SoundShare-$Version.msix"
if ($LASTEXITCODE) { throw "MSIX packing failed" }
Get-ChildItem $dist -File | ForEach-Object { "{0,-34} {1,6:N1} MB" -f $_.Name, ($_.Length / 1MB) }

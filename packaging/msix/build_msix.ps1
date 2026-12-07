# Builds Gigarow.msix from the PyInstaller output for upload to the Microsoft Store.
# Needs the Windows SDK (makeappx.exe). Run from the repository root after PyInstaller.
$ErrorActionPreference = "Stop"
$sdk = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin\*\x64\makeappx.exe" | Sort-Object FullName -Descending | Select-Object -First 1
if (-not $sdk) { throw "makeappx.exe not found - install the Windows 10/11 SDK" }
$stage = "build\msix"
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
Copy-Item "dist\Gigarow" $stage -Recurse
Copy-Item "packaging\msix\AppxManifest.xml" "$stage\AppxManifest.xml"
New-Item -ItemType Directory -Force "Output" | Out-Null
& $sdk.FullName pack /d $stage /p "Output\Gigarow.msix" /o
Write-Host "Created Output\Gigarow.msix - upload it in Partner Center (the Store signs it)."

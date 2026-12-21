# Build OpenShareMouse for Windows: the app folder, a zip of it, and an MSIX
# package for the Microsoft Store.
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
#
# Environment (all optional):
#   PYTHON                  the Python to build with (default .venv\Scripts\python.exe)
#   MSIX_IDENTITY_NAME      Package/Identity/Name (default: the Store listing's, from
#                           Partner Center > OpenShareMouse > Product identity)
#   MSIX_PUBLISHER          Package/Identity/Publisher, "CN=..." (default: the Store's)
#   MSIX_PUBLISHER_DISPLAY  Package/Properties/PublisherDisplayName (default: the Store's)
#   MSIX_SIGN_PFX           a .pfx to sign the MSIX with, for installing it outside
#                           the Store (the Store signs its own copy); its password
#                           in MSIX_SIGN_PASSWORD. Its subject must equal MSIX_PUBLISHER.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$py = if ($env:PYTHON) { $env:PYTHON } else { ".venv\Scripts\python.exe" }
$version = & $py -c "import sys; sys.path.insert(0, 'src'); import opensharemouse; print(opensharemouse.__version__)"
$parts = @($version.Split(".") + @("0", "0", "0", "0"))[0..3]
$version4 = $parts -join "."
$out = Join-Path $PWD "build\windows"
$dist = Join-Path $out "dist\OpenShareMouse"
$zip = Join-Path $out "OpenShareMouse-$version-windows.zip"
$msix = Join-Path $out "OpenShareMouse-$version.msix"

Write-Host "== OpenShareMouse $version"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force $out | Out-Null

& $py -m pip install -q pyinstaller
if ($LASTEXITCODE) { throw "pip install pyinstaller failed" }
& $py packaging\make_icons.py "$out\icons" | Out-Null
if ($LASTEXITCODE) { throw "make_icons failed" }

# the exe's file properties (Explorer > Properties > Details)
$tuple = $parts -join ", "
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($tuple), prodvers=($tuple)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'OpenShareMouse contributors'),
      StringStruct('FileDescription', 'OpenShareMouse'),
      StringStruct('FileVersion', '$version'),
      StringStruct('InternalName', 'OpenShareMouse'),
      StringStruct('LegalCopyright', 'MIT License. Free and open source.'),
      StringStruct('OriginalFilename', 'OpenShareMouse.exe'),
      StringStruct('ProductName', 'OpenShareMouse'),
      StringStruct('ProductVersion', '$version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Encoding UTF8 "$out\version.txt"

Write-Host "== building the app"
& $py -m PyInstaller --noconfirm --clean --log-level WARN --windowed --onedir `
  --name OpenShareMouse --paths src `
  --collect-submodules opensharemouse --collect-data opensharemouse `
  --icon "$out\icons\OpenShareMouse.ico" --version-file "$out\version.txt" `
  --distpath "$out\dist" --workpath "$out\work" --specpath $out `
  packaging\launch.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

Write-Host "== zipping"
Compress-Archive -Path $dist -DestinationPath $zip

Write-Host "== making the MSIX"
$kits = "${env:ProgramFiles(x86)}\Windows Kits\10\bin"
$makeappx = Get-ChildItem $kits -Recurse -Filter makeappx.exe -ErrorAction SilentlyContinue |
  Where-Object { $_.FullName -match "\\x64\\" } | Sort-Object FullName | Select-Object -Last 1
if (-not $makeappx) {
  Write-Warning "makeappx.exe not found (install the Windows SDK): skipping the MSIX"
} else {
  $stage = Join-Path $out "msix"
  New-Item -ItemType Directory -Force "$stage\Assets" | Out-Null
  Copy-Item -Recurse $dist "$stage\OpenShareMouse"
  Copy-Item "$out\icons\msix\*.png" "$stage\Assets"
  $name = if ($env:MSIX_IDENTITY_NAME) { $env:MSIX_IDENTITY_NAME } else { "BlueRnD.OpenShareMouse" }
  $publisher = if ($env:MSIX_PUBLISHER) { $env:MSIX_PUBLISHER } else { "CN=855EFAB0-BB3B-4D72-A57E-958A25611E5A" }
  $display = if ($env:MSIX_PUBLISHER_DISPLAY) { $env:MSIX_PUBLISHER_DISPLAY } else { "Blue RnD" }
  $esc = { param($s) [System.Security.SecurityElement]::Escape($s) }
  (Get-Content -Raw packaging\AppxManifest.xml).
    Replace("{IDENTITY_NAME}", (& $esc $name)).
    Replace("{PUBLISHER}", (& $esc $publisher)).
    Replace("{PUBLISHER_DISPLAY}", (& $esc $display)).
    Replace("{VERSION}", $version4) |
    Set-Content -Encoding UTF8 "$stage\AppxManifest.xml"
  & $makeappx.FullName pack /o /d $stage /p $msix | Out-Null
  if ($LASTEXITCODE) { throw "makeappx failed" }
  if ($env:MSIX_SIGN_PFX) {
    $signtool = Join-Path $makeappx.DirectoryName "signtool.exe"
    & $signtool sign /fd SHA256 /f $env:MSIX_SIGN_PFX /p $env:MSIX_SIGN_PASSWORD $msix
    if ($LASTEXITCODE) { throw "signtool failed" }
  }
}

Write-Host "== done"
Write-Host "App:  $dist\OpenShareMouse.exe"
Write-Host "Zip:  $zip"
if (Test-Path $msix) { Write-Host "MSIX: $msix" }

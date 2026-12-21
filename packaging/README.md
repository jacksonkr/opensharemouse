# Packaging

Standalone builds use PyInstaller and `launch.py` as the entry point. A packaged
build (`sys.frozen`) restarts itself as its own executable and does not watch
its files for updates (the store or installer updates it). On first run with no
password it opens a setup page in the browser.

## Windows (folder, zip and MSIX for the Microsoft Store)

```
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

Output in `build\windows\`: `dist\OpenShareMouse\OpenShareMouse.exe` (with the app
icon and version details), `OpenShareMouse-<version>-windows.zip` of that folder,
and `OpenShareMouse-<version>.msix` (needs `makeappx.exe` from the Windows SDK).

The MSIX (`packaging/AppxManifest.xml`) runs the app full trust, starts it at
login with a `StartupTask` (the user can turn it off in Settings > Apps >
Startup; the app then adds no Startup shortcut of its own), and opens TCP 24850
and UDP 24851 on private and domain networks in the firewall.

For the Store: reserve the name "OpenShareMouse" in Partner Center, then build
with the identity it shows under Product identity:

```
$env:MSIX_IDENTITY_NAME = "12345Publisher.OpenShareMouse"
$env:MSIX_PUBLISHER = "CN=XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX"
$env:MSIX_PUBLISHER_DISPLAY = "Your publisher name"
```

and upload the unsigned `.msix`: the Store signs it. To install an MSIX outside
the Store it must be signed (`MSIX_SIGN_PFX`, `MSIX_SIGN_PASSWORD`) with a
certificate the PC trusts.

## macOS (.app, signed and notarized for download)

```
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onedir --windowed --name OpenShareMouse \
  --paths src --collect-submodules opensharemouse --collect-data opensharemouse \
  --osx-bundle-identifier com.jacksonkr.opensharemouse packaging/launch.py
```

Output: `dist/OpenShareMouse.app`. Still to do:
- `LSUIElement = true` in Info.plist (menu bar app, no Dock icon) and an .icns icon
- codesign with the Developer ID Application certificate and the hardened
  runtime, then notarize (`xcrun notarytool`) and staple
- start at login with SMAppService
- The Mac App Store is unlikely to accept it: sandboxed apps can't post input
  events to other apps.

# Packaging

Standalone builds use PyInstaller and `launch.py` as the entry point. A packaged
build (`sys.frozen`) restarts itself as its own executable and does not watch
its files for updates (the store or installer updates it). On first run with no
password it opens a setup page in the browser.

## Windows (.exe, then MSIX for the Microsoft Store)

```
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onedir --windowed --name OpenShareMouse ^
  --paths src --collect-submodules opensharemouse --collect-data opensharemouse ^
  packaging/launch.py
```

Output: `dist/OpenShareMouse/OpenShareMouse.exe`. Still to do for the Store:
- app icon (`--icon`) and version resource
- MSIX manifest: `runFullTrust`, a `StartupTask` for start at login, and a
  firewall rule for TCP/UDP 24850-24851 on private networks
- sign with the Partner Center identity; reserve the name "OpenShareMouse"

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

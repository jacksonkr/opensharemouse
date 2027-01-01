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

For the Store: the name "OpenShareMouse" is reserved in Partner Center (Store ID
9PKK985FFQQK, https://apps.microsoft.com/detail/9PKK985FFQQK; submit within three
months of 21 Dec 2026 to keep it). The build uses its Product identity by default
(`BlueRnD.OpenShareMouse`, publisher Blue RnD); override with `MSIX_IDENTITY_NAME`,
`MSIX_PUBLISHER` and `MSIX_PUBLISHER_DISPLAY` for a different listing,
and upload the unsigned `.msix`: the Store signs it. To install an MSIX outside
the Store it must be signed (`MSIX_SIGN_PFX`, `MSIX_SIGN_PASSWORD`) with a
certificate the PC trusts.

## macOS (.app, signed and notarized for download)

```
SIGN_IDENTITY="Developer ID Application: Name (TEAMID)" \
NOTARY_KEY=AuthKey_XXXX.p8 NOTARY_KEY_ID=XXXX NOTARY_ISSUER=<issuer id> \
  packaging/build_mac.sh
```

Output: `build/mac/OpenShareMouse-<version>-macos.dmg`, with the app and the DMG
both signed, notarized and stapled. `NOTARY_PROFILE` (a notarytool keychain
profile) works in place of the three `NOTARY_KEY` variables. Without
`SIGN_IDENTITY` the app is signed ad hoc and only runs on the Mac that built it.

The build runs on the building Mac's architecture only, and on the oldest macOS
its Python supports: with Xcode's Python 3.9 that is Apple silicon, macOS 14.

Still to do:
- start at login with SMAppService
- The Mac App Store is unlikely to accept it: sandboxed apps can't post input
  events to other apps.

#!/bin/bash
# Build OpenShareMouse.app and a DMG for macOS.
#
#   packaging/build_mac.sh
#
# Environment:
#   PYTHON          the Python to build with (default .venv/bin/python)
#   SIGN_IDENTITY   "Developer ID Application: Name (TEAMID)" to sign for
#                   distribution; without it the app is signed ad hoc, which
#                   only runs on the Mac that built it
#   NOTARY_PROFILE  a notarytool keychain profile (xcrun notarytool
#                   store-credentials): notarize and staple the DMG
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-.venv/bin/python}"
VERSION="$("$PY" -c 'import sys; sys.path.insert(0, "src"); import opensharemouse; print(opensharemouse.__version__)')"
BUNDLE_ID="io.github.opensharemouse"
OUT="$PWD/build/mac"
APP="$OUT/dist/OpenShareMouse.app"
DMG="$OUT/OpenShareMouse-$VERSION.dmg"
SIGN="${SIGN_IDENTITY:--}"

echo "== OpenShareMouse $VERSION"
rm -rf "$OUT"
mkdir -p "$OUT"

"$PY" -m pip install -q pyinstaller
"$PY" packaging/make_icons.py "$OUT/icons" >/dev/null
iconutil -c icns "$OUT/icons/OpenShareMouse.iconset" -o "$OUT/OpenShareMouse.icns"

echo "== building the app"
"$PY" -m PyInstaller --noconfirm --clean --log-level WARN --windowed --onedir \
  --name OpenShareMouse --paths src \
  --collect-submodules opensharemouse --collect-data opensharemouse \
  --icon "$OUT/OpenShareMouse.icns" --osx-bundle-identifier "$BUNDLE_ID" \
  --distpath "$OUT/dist" --workpath "$OUT/work" --specpath "$OUT" \
  packaging/launch.py

plist="$APP/Contents/Info.plist"
setkey() {   # setkey KEY TYPE VALUE
  /usr/libexec/PlistBuddy -c "Set :$1 $3" "$plist" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$plist"
}
setkey LSUIElement bool true                 # menu bar app: no Dock icon
setkey CFBundleDisplayName string OpenShareMouse
setkey CFBundleShortVersionString string "$VERSION"
setkey CFBundleVersion string "$VERSION"
setkey LSMinimumSystemVersion string 11.0
setkey NSHumanReadableCopyright string "MIT License. Free and open source."

echo "== signing ($([ "$SIGN" = "-" ] && echo "ad hoc: this Mac only" || echo "$SIGN"))"
sign_args=(--force --deep --options runtime --entitlements packaging/entitlements.plist --sign "$SIGN")
[ "$SIGN" != "-" ] && sign_args+=(--timestamp)
codesign "${sign_args[@]}" "$APP"
codesign --verify --deep --strict "$APP"

echo "== making the DMG"
stage="$OUT/dmg"
mkdir -p "$stage"
cp -R "$APP" "$stage/"
ln -s /Applications "$stage/Applications"
hdiutil create -quiet -volname "OpenShareMouse" -srcfolder "$stage" -ov -format UDZO "$DMG"
rm -rf "$stage"
if [ "$SIGN" != "-" ]; then
  codesign --force --timestamp --sign "$SIGN" "$DMG"
fi

if [ -n "${NOTARY_PROFILE:-}" ]; then
  echo "== notarizing (this takes a few minutes)"
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
  spctl --assess --type open --context context:primary-signature -v "$DMG"
fi

echo "== done"
echo "App: $APP"
echo "DMG: $DMG"

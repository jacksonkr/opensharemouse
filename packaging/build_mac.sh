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
#                   store-credentials): notarize and staple the app and DMG
#   NOTARY_KEY, NOTARY_KEY_ID, NOTARY_ISSUER
#                   or an App Store Connect API key (.p8 path, key ID, issuer)
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-.venv/bin/python}"
VERSION="$("$PY" -c 'import sys; sys.path.insert(0, "src"); import opensharemouse; print(opensharemouse.__version__)')"
BUNDLE_ID="io.github.opensharemouse"
OUT="$PWD/build/mac"
APP="$OUT/dist/OpenShareMouse.app"
DMG="$OUT/OpenShareMouse-$VERSION-macos.dmg"
SIGN="${SIGN_IDENTITY:--}"

notary=()
if [ -n "${NOTARY_PROFILE:-}" ]; then
  notary=(--keychain-profile "$NOTARY_PROFILE")
elif [ -n "${NOTARY_KEY:-}" ]; then
  notary=(--key "$NOTARY_KEY" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER")
fi

# notarytool exits 0 even when Apple answers "Invalid", so check the status.
notarize() {   # notarize FILE
  local result id status
  result="$(xcrun notarytool submit "$1" "${notary[@]}" --wait --output-format plist)"
  id="$(plutil -extract id raw - <<<"$result")"
  status="$(plutil -extract status raw - <<<"$result")"
  echo "$(basename "$1"): $status ($id)"
  if [ "$status" != "Accepted" ]; then
    xcrun notarytool log "$id" "${notary[@]}"
    return 1
  fi
}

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
# the oldest macOS every bundled binary runs on (it depends on the Python used)
MIN_MACOS="$(find "$APP/Contents" -type f \( -perm -100 -o -name '*.so' -o -name '*.dylib' \) \
  -exec vtool -show-build {} \; 2>/dev/null | awk '$1 == "minos" {print $2}' | sort -V | tail -1)"
[ -n "$MIN_MACOS" ]
setkey LSMinimumSystemVersion string "$MIN_MACOS"
setkey NSHumanReadableCopyright string "MIT License. Free and open source."

echo "== signing ($([ "$SIGN" = "-" ] && echo "ad hoc: this Mac only" || echo "$SIGN"))"
sign_args=(--force --options runtime --sign "$SIGN")
[ "$SIGN" != "-" ] && sign_args+=(--timestamp)
# inside out: loose libraries, then frameworks, then the app, which alone gets
# the entitlements
find "$APP/Contents" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 \
  | xargs -0 codesign "${sign_args[@]}"
find "$APP/Contents" -type d -name '*.framework' -print0 \
  | xargs -0 codesign "${sign_args[@]}"
codesign "${sign_args[@]}" --entitlements packaging/entitlements.plist "$APP"
codesign --verify --deep --strict "$APP"

if [ ${#notary[@]} -gt 0 ]; then
  echo "== notarizing the app (this takes a few minutes)"
  ditto -c -k --keepParent "$APP" "$OUT/app.zip"
  notarize "$OUT/app.zip"
  rm "$OUT/app.zip"
  xcrun stapler staple "$APP"
  spctl --assess --type execute -vv "$APP"
fi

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

if [ ${#notary[@]} -gt 0 ]; then
  echo "== notarizing the DMG"
  notarize "$DMG"
  xcrun stapler staple "$DMG"
  spctl --assess --type open --context context:primary-signature -vv "$DMG"
fi

echo "== done"
echo "App: $APP"
echo "DMG: $DMG"

#!/usr/bin/env bash
# Mac 用の配布物 dist/exner-ime-<版>-macos-arm64.dmg を作る。
# 中身は自作のインストーラー画面「Exner IME インストーラー.app」(setup/ExnerSetup.swift) で、
# その中に build_pkg.sh で作った .pkg を入れる (Windows 版の「自作の画面＋中で Inno を無音で動かす」と同じ作り)。
#
# 使い方 (Mac で): packaging/macos/build_setup.sh [build_pkg.sh に渡す引数]
#   dist/exner-ime-<版>-macos-arm64.pkg が無ければ先に build_pkg.sh を走らせる。SKIP_PKG=1 で作り直さない。
# 署名 (任意): EXNER_APP_SIGN_ID があれば Developer ID で署名する。無ければ ad-hoc。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VERSION="$(python3 -c "import sys; sys.path.insert(0, '$REPO_ROOT/src'); import exner; print(exner.__version__)")"
PKG="$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64.pkg"
WORK="$REPO_ROOT/build/macos-setup"
APP_NAME="Exner IME インストーラー"
APP="$WORK/dmg/$APP_NAME.app"
OUT="$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64.dmg"
APP_SIGN="${EXNER_APP_SIGN_ID:--}"

if [[ "${SKIP_PKG:-0}" != "1" || ! -f "$PKG" ]]; then
  "$REPO_ROOT/packaging/macos/build_pkg.sh" "$@"
fi

echo "==> インストーラーの画面"
rm -rf "$WORK"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>ja</string>
  <key>CFBundleExecutable</key><string>ExnerSetup</string>
  <key>CFBundleIdentifier</key><string>jp.exner.ExnerSetup</string>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleIconFile</key><string>app.icns</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST
swiftc -O -target arm64-apple-macos13.0 -framework Cocoa -framework Carbon -framework QuartzCore \
  "$REPO_ROOT/packaging/macos/setup/ExnerSetup.swift" -o "$APP/Contents/MacOS/ExnerSetup"
cp "$REPO_ROOT/assets/installer/logo.png" "$APP/Contents/Resources/logo.png"
cp "$REPO_ROOT/assets/installer/tile.png" "$APP/Contents/Resources/tile.png"
cp "$REPO_ROOT/LICENSE" "$APP/Contents/Resources/LICENSE.txt"
cp "$PKG" "$APP/Contents/Resources/"
# アイコン (assets/app.png から .icns を作る)
ICONSET="$WORK/app.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256; do
  sips -z $s $s "$REPO_ROOT/assets/app.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$REPO_ROOT/assets/app.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/app.icns"

SIGN_OPTS=(--force --sign "$APP_SIGN")
[[ "$APP_SIGN" != "-" ]] && SIGN_OPTS+=(--options runtime --timestamp)
codesign "${SIGN_OPTS[@]}" "$APP"
codesign --verify --strict "$APP"

"$APP/Contents/MacOS/ExnerSetup" --check-text   # 画面の文が途切れないか

echo "==> .dmg"
rm -f "$OUT"
hdiutil create -volname "Exner IME $VERSION" -srcfolder "$WORK/dmg" -fs HFS+ -format UDZO -ov "$OUT" >/dev/null
echo "作成完了: $OUT ($(du -h "$OUT" | cut -f1))"

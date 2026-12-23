#!/usr/bin/env bash
# ユーザー辞書の窓 ExnerDictionary.app を作る (build_pkg.sh・build_macos.sh から使う)。署名は呼んだ側で。
# 使い方: packaging/macos/build_dictionary_app.sh <置き場 (ExnerIME.app/Contents/Resources)> <版>
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DEST="$1"
VERSION="$2"
APP="$DEST/ExnerDictionary.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
sed -e "s|__VERSION__|$VERSION|g" "$REPO_ROOT/packaging/macos/ExnerDictionary-Info.plist" > "$APP/Contents/Info.plist"
swiftc -O -target arm64-apple-macos13.0 -framework Cocoa \
  "$REPO_ROOT/packaging/macos/ExnerDictionary.swift" -o "$APP/Contents/MacOS/ExnerDictionary"
# 左上の「○ Exner 日本語入力」(Windows の設定の窓と同じ画像)
cp "$REPO_ROOT/assets/lockup/lockup_200.png" "$APP/Contents/Resources/"
# Dock に出るアイコン (assets/app.png から .icns を作る)
ICONSET="$(mktemp -d)/app.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256; do
  sips -z $s $s "$REPO_ROOT/assets/app.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$REPO_ROOT/assets/app.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/app.icns"
rm -rf "$(dirname "$ICONSET")"

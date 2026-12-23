#!/usr/bin/env bash
# Apple Silicon Mac 用の Exner IME インストーラー dist/exner-ime-<版>-macos-arm64.pkg を作る。
#
# 入るもの: /Library/Input Methods/ExnerIME.app
#   Contents/MacOS/ExnerIME          入力方式 (InputMethodKit、ExnerIMK.swift)
#   Contents/Resources/python/       同梱の Python (python-build-standalone、uv で取得) と依存
#   Contents/Resources/app/          Exner IME 本体 (src・assets・同梱の並べ替えモデル models/lm)
#   Contents/Resources/exner-daemon  変換の常駐プロセスを起こすスクリプト
#   Contents/Resources/ExnerDictionary.app  ユーザー辞書の窓 (入力メニューの「ユーザー辞書…」)
# 利用者の Mac に Python・Homebrew・Xcode は要らない。
#
# 使い方 (Mac で): packaging/macos/build_pkg.sh [--exner-lm DIR]
#   --exner-lm DIR  同梱する Exner LM (model.int8.onnx・tokenizer.json・exner-lm.json) の場所。
#                   既定は models/exner-lm。無ければ同梱せずに作る (Mozc の辞書と並べ替えモデルで動く)
# 署名 (任意): 環境変数 EXNER_APP_SIGN_ID (Developer ID Application) と EXNER_PKG_SIGN_ID (Developer ID Installer)
#   があればそれで署名する。無ければアプリは ad-hoc 署名、.pkg は署名なし。
# 前提: macOS (arm64)・Xcode Command Line Tools (swiftc, pkgbuild, productbuild)・uv・インターネット
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY_VERSION="${EXNER_PY_VERSION:-3.12}"
EXNER_LM_DIR="$REPO_ROOT/models/exner-lm"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --exner-lm) EXNER_LM_DIR="$2"; shift 2 ;;
    *) echo "不明な引数: $1" >&2; exit 2 ;;
  esac
done
[[ "$(uname -s)" == "Darwin" && "$(uname -m)" == "arm64" ]] || { echo "エラー: Apple Silicon の Mac で動かしてください" >&2; exit 1; }

VERSION="$(python3 -c "import sys; sys.path.insert(0, '$REPO_ROOT/src'); import exner; print(exner.__version__)")"
WORK="$REPO_ROOT/build/macos-pkg"
APP="$WORK/root/ExnerIME.app"
RES="$APP/Contents/Resources"
OUT="$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64.pkg"
APP_SIGN="${EXNER_APP_SIGN_ID:--}"

echo "==> Exner IME $VERSION の .pkg (macOS arm64) を作ります"
rm -rf "$WORK"
mkdir -p "$APP/Contents/MacOS" "$RES/app" "$REPO_ROOT/dist"

echo "==> 1. 入力方式 (Swift)"
sed -e "s|__VERSION__|$VERSION|g" "$REPO_ROOT/packaging/macos/Info.plist" > "$APP/Contents/Info.plist"
cp "$REPO_ROOT/assets/app.png" "$RES/app.png"
# 入力メニュー(テンプレートの輪)と設定の一覧のアイコン。1x と 2x を 1 つの .tiff に
tiffutil -cathidpicheck "$REPO_ROOT/assets/macos/menu.png" "$REPO_ROOT/assets/macos/menu@2x.png" -out "$RES/menu.tiff" >/dev/null
tiffutil -cathidpicheck "$REPO_ROOT/assets/macos/list.png" "$REPO_ROOT/assets/macos/list@2x.png" -out "$RES/list.tiff" >/dev/null
# 入力ソースの一覧で ID ではなく「Exner IME」と出すための名前
cp -R "$REPO_ROOT/packaging/macos/ja.lproj" "$REPO_ROOT/packaging/macos/en.lproj" "$RES/"
swiftc -O -target arm64-apple-macos13.0 -framework Cocoa -framework InputMethodKit -framework Carbon \
  "$REPO_ROOT/packaging/macos/ExnerIMK.swift" -o "$APP/Contents/MacOS/ExnerIME"
# ユーザー辞書の窓 (入力メニューの「ユーザー辞書…」で開く別のアプリ)
"$REPO_ROOT/packaging/macos/build_dictionary_app.sh" "$RES" "$VERSION"

echo "==> 2. 同梱する Python $PY_VERSION と依存 (requirements.txt)"
command -v uv >/dev/null || { echo "エラー: uv が見つかりません (https://docs.astral.sh/uv/)" >&2; exit 1; }
UV_PYTHON_INSTALL_DIR="$WORK/uv-python" uv python install "$PY_VERSION" >/dev/null
PY_SRC="$(UV_PYTHON_INSTALL_DIR="$WORK/uv-python" uv python find --managed-python "$PY_VERSION")"
PY_HOME="$(cd "$(dirname "$PY_SRC")/.." && pwd -P)"
mkdir -p "$RES/python"
cp -a "$PY_HOME/." "$RES/python/"
rm -f "$RES/python/lib/python$PY_VERSION/EXTERNALLY-MANAGED"
PY="$RES/python/bin/python3"
"$PY" -m pip install --no-cache-dir --disable-pip-version-check --no-warn-script-location -q -r "$REPO_ROOT/requirements.txt"
"$PY" -m pip uninstall -y -q pip 2>/dev/null || true
rm -rf "$RES/python/lib/python$PY_VERSION/"{idlelib,ensurepip,lib2to3,turtledemo,test} \
       "$RES/python/lib/python$PY_VERSION/site-packages/"*/tests "$RES/python/share" "$RES/python/include"
find "$RES/python" -name "__pycache__" -type d -prune -exec rm -rf {} +

echo "==> 3. Exner IME 本体"
cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$RES/app/"
find "$RES/app" -name "__pycache__" -type d -prune -exec rm -rf {} +
cp "$REPO_ROOT/LICENSE" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$RES/app/"
if [ -f "$REPO_ROOT/models/lm/model.onnx" ]; then
  mkdir -p "$RES/app/models"
  cp -R "$REPO_ROOT/models/lm" "$RES/app/models/"
else
  echo "    注意: models/lm (同梱の並べ替えモデル) がないので入れません (Mozc の辞書変換だけで動きます)"
fi
if [ -f "$EXNER_LM_DIR/exner-lm.json" ]; then
  echo "    Exner LM を同梱します ($EXNER_LM_DIR)"
  mkdir -p "$RES/app/models/exner-lm"
  cp "$EXNER_LM_DIR"/{model.int8.onnx,tokenizer.json,exner-lm.json} "$RES/app/models/exner-lm/"
  [ -f "$EXNER_LM_DIR/LICENSE.txt" ] && cp "$EXNER_LM_DIR/LICENSE.txt" "$RES/app/models/exner-lm/"
else
  echo "    注意: Exner LM ($EXNER_LM_DIR) がないので入れません"
fi
"$PY" -m compileall -q "$RES/app/src" "$RES/python/lib" >/dev/null || true

cat > "$RES/exner-daemon" <<'SH'
#!/bin/sh
# Exner IME の変換の常駐プロセス。入力方式 (ExnerIME) が必要なときに起こす。
RES="$(cd "$(dirname "$0")" && pwd)"
export PYTHONPATH="$RES/app/src"
exec "$RES/python/bin/python3" -s -m exner.posix_ipc "$@"
SH
chmod 755 "$RES/exner-daemon"

echo "==> 4. 署名 ($APP_SIGN)"
# 中の .so・.dylib・実行ファイルを先に、最後にアプリ全体を署名する (Apple Silicon は署名のない実行コードを動かさない)
SIGN_OPTS=(--force --sign "$APP_SIGN")
[[ "$APP_SIGN" != "-" ]] && SIGN_OPTS+=(--options runtime --timestamp)
find "$RES" -type f \( -name "*.so" -o -name "*.dylib" \) -print0 | xargs -0 codesign "${SIGN_OPTS[@]}"
codesign "${SIGN_OPTS[@]}" "$RES/python/bin/python$PY_VERSION"
codesign "${SIGN_OPTS[@]}" "$RES/ExnerDictionary.app"
codesign "${SIGN_OPTS[@]}" "$APP"
codesign --verify --deep --strict "$APP"

echo "==> 5. .pkg"
pkgbuild --root "$WORK/root" --install-location "/Library/Input Methods" \
  --identifier jp.exner.inputmethod.ExnerIME.pkg --version "$VERSION" \
  --scripts "$REPO_ROOT/packaging/macos/pkg-scripts" \
  --component-plist "$REPO_ROOT/packaging/macos/component.plist" \
  "$WORK/ExnerIME-component.pkg"
sed -e "s|__VERSION__|$VERSION|g" "$REPO_ROOT/packaging/macos/distribution.xml" > "$WORK/distribution.xml"
mkdir -p "$WORK/resources"
cp "$REPO_ROOT/packaging/macos/pkg-resources/"* "$WORK/resources/" 2>/dev/null || true
PB_OPTS=()
[[ -n "${EXNER_PKG_SIGN_ID:-}" ]] && PB_OPTS+=(--sign "$EXNER_PKG_SIGN_ID")
productbuild --distribution "$WORK/distribution.xml" --package-path "$WORK" --resources "$WORK/resources" \
  ${PB_OPTS[@]+"${PB_OPTS[@]}"} "$OUT"
echo "作成完了: $OUT ($(du -h "$OUT" | cut -f1))"

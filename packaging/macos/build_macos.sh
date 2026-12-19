#!/usr/bin/env bash
# Apple Silicon Mac (macOS 13 以上) で ExnerIME.app (InputMethodKit) と配布用 .pkg をビルド・導入するスクリプト。
# 前提: Xcode Command Line Tools (swiftc, pkgbuild) と Python 3.11+ (brew install python@3.12 など)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VERSION="${EXNER_VERSION:-1.0.0}"
BUILD_DIR="$REPO_ROOT/build/macos"
APP_BUNDLE="$BUILD_DIR/ExnerIME.app"
SUPPORT_DIR="$HOME/Library/Application Support/ExnerIME"
INSTALL_IM_DIR="$HOME/Library/Input Methods"

echo "==> 1. InputMethodKit アプリバンドルのビルド (arm64)"
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$REPO_ROOT/packaging/macos/Info.plist" "$APP_BUNDLE/Contents/Info.plist"
cp "$REPO_ROOT/assets/app.png" "$APP_BUNDLE/Contents/Resources/app.png"

swiftc -O -target arm64-apple-macos13.0 \
  -framework Cocoa -framework InputMethodKit \
  "$REPO_ROOT/packaging/macos/ExnerIMK.swift" \
  -o "$APP_BUNDLE/Contents/MacOS/ExnerIME"

codesign --force --deep --sign - "$APP_BUNDLE"

if [[ "${1:-}" == "--install" ]]; then
  echo "==> 2. Python 変換デーモン環境の構築 ($SUPPORT_DIR)"
  mkdir -p "$SUPPORT_DIR/libexec" "$SUPPORT_DIR/models/exner-lm" "$INSTALL_IM_DIR"
  PY_BIN="${PYTHON:-python3}"
  "$PY_BIN" -m venv "$SUPPORT_DIR/venv"
  "$SUPPORT_DIR/venv/bin/pip" install --upgrade pip
  "$SUPPORT_DIR/venv/bin/pip" install "mozcpy==0.3.0" "mecab-python3>=1.0.9" "numpy>=2.0" "onnxruntime>=1.20.1" "tokenizers>=0.21.0" "sentencepiece>=0.2.0"

  rm -rf "$SUPPORT_DIR/app"
  mkdir -p "$SUPPORT_DIR/app"
  cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$SUPPORT_DIR/app/"
  [ -f "$REPO_ROOT/LICENSE" ] && cp "$REPO_ROOT/LICENSE" "$SUPPORT_DIR/app/"
  if [ -d "$REPO_ROOT/models/lm" ]; then
    mkdir -p "$SUPPORT_DIR/app/models"
    cp -R "$REPO_ROOT/models/lm" "$SUPPORT_DIR/app/models/"
  fi

  cat > "$SUPPORT_DIR/libexec/exner-daemon" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$SUPPORT_DIR/app/src:\${PYTHONPATH:-}"
exec "$SUPPORT_DIR/venv/bin/python3" -m exner.posix_ipc
EOF
  chmod +x "$SUPPORT_DIR/libexec/exner-daemon"

  echo "==> 3. ~/Library/Input Methods/ExnerIME.app への配置"
  pkill -f "ExnerIME.app/Contents/MacOS/ExnerIME" || true
  pkill -f "exner.posix_ipc" || true
  rm -rf "$INSTALL_IM_DIR/ExnerIME.app"
  cp -R "$APP_BUNDLE" "$INSTALL_IM_DIR/ExnerIME.app"

  cat <<EOF

macOS への導入が完了しました。
1. Exner LM モデル(model.int8.onnx, tokenizer.json, exner-lm.json)を次へ配置してください:
   $SUPPORT_DIR/models/exner-lm/
2. システム設定 → キーボード → テキスト入力 → 編集 →「＋」→ 日本語 →「Exner IME」を追加してください。
   (一覧に出ない場合は一度ログアウトして再ログインすると macOS に認識されます)
EOF
fi

if [[ "${1:-}" == "--pkg" ]]; then
  echo "==> 配布用アーカイブの作成 ($REPO_ROOT/dist)"
  mkdir -p "$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64"
  cp -R "$APP_BUNDLE" "$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64/"
  cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$REPO_ROOT/packaging" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$REPO_ROOT/README.md" "$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64/"
  [ -f "$REPO_ROOT/LICENSE" ] && cp "$REPO_ROOT/LICENSE" "$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64/"
  (cd "$REPO_ROOT/dist" && tar -czf "exner-ime-$VERSION-macos-arm64.tar.gz" "exner-ime-$VERSION-macos-arm64")
  echo "作成完了: $REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64.tar.gz"
fi

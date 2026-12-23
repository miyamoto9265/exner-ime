#!/usr/bin/env bash
# Apple Silicon Mac (macOS 13 以上) で ExnerIME.app (InputMethodKit) と配布アーカイブをビルド・導入するスクリプト。
# 前提:
#   - リポジトリからのビルド時: Xcode Command Line Tools (swiftc, codesign) と Python 3.11+
#   - 配布アーカイブ(ビルド済み ExnerIME.app 同梱)からの導入時: Python 3.11+ のみ(swiftc 不要)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VERSION="$(python3 -c "import sys; sys.path.insert(0, '$REPO_ROOT/src'); import exner; print(exner.__version__)" 2>/dev/null || echo "${EXNER_VERSION:?src/exner の版を読めませんでした}")"
BUILD_DIR="$REPO_ROOT/build/macos"
APP_BUNDLE="$BUILD_DIR/ExnerIME.app"
PREBUILT_BUNDLE="$REPO_ROOT/ExnerIME.app"
SUPPORT_DIR="$HOME/Library/Application Support/ExnerIME"
INSTALL_IM_DIR="$HOME/Library/Input Methods"

if [[ -d "$PREBUILT_BUNDLE" && "${1:-}" == "--install" && "${FORCE_BUILD:-0}" != "1" ]]; then
  echo "==> 1. 同梱のビルド済み ExnerIME.app を使用します"
  APP_BUNDLE="$PREBUILT_BUNDLE"
else
  echo "==> 1. InputMethodKit アプリバンドルのビルド (arm64)"
  if ! command -v swiftc >/dev/null 2>&1; then
    echo "エラー: swiftc が見つかりません。xcode-select --install で Command Line Tools を導入してください。" >&2
    exit 1
  fi
  rm -rf "$APP_BUNDLE"
  mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
  sed -e "s|__VERSION__|$VERSION|g" "$REPO_ROOT/packaging/macos/Info.plist" > "$APP_BUNDLE/Contents/Info.plist"
  cp "$REPO_ROOT/assets/app.png" "$APP_BUNDLE/Contents/Resources/app.png"

  swiftc -O -target arm64-apple-macos13.0 \
    -framework Cocoa -framework InputMethodKit \
    "$REPO_ROOT/packaging/macos/ExnerIMK.swift" \
    -o "$APP_BUNDLE/Contents/MacOS/ExnerIME"
  "$REPO_ROOT/packaging/macos/build_dictionary_app.sh" "$APP_BUNDLE/Contents/Resources" "$VERSION"
  codesign --force --sign - "$APP_BUNDLE/Contents/Resources/ExnerDictionary.app"

  codesign --force --deep --sign - "$APP_BUNDLE"
fi

if [[ "${1:-}" == "--install" ]]; then
  echo "==> 2. Python 変換デーモン環境の構築 ($SUPPORT_DIR)"
  PY_BIN="${PYTHON:-}"
  if [[ -z "$PY_BIN" ]]; then
    for cand in python3.13 python3.12 python3.11 /opt/homebrew/bin/python3 python3; do
      if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
        PY_BIN="$cand"
        break
      fi
    done
  fi
  if [[ -z "$PY_BIN" ]]; then
    echo "エラー: Python 3.11 以上が見つかりません。brew install python@3.12 などで導入してください。" >&2
    exit 1
  fi
  echo "    使用する Python: $("$PY_BIN" --version) ($PY_BIN)"

  mkdir -p "$SUPPORT_DIR/libexec" "$SUPPORT_DIR/models/exner-lm" "$INSTALL_IM_DIR"
  "$PY_BIN" -m venv "$SUPPORT_DIR/venv"
  "$SUPPORT_DIR/venv/bin/pip" install --upgrade pip
  "$SUPPORT_DIR/venv/bin/pip" install -r "$REPO_ROOT/requirements.txt"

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
  xattr -dr com.apple.quarantine "$INSTALL_IM_DIR/ExnerIME.app" 2>/dev/null || true

  cat <<EOF

macOS への導入が完了しました。
1. Exner LM モデル(model.int8.onnx, tokenizer.json, exner-lm.json)を次へ配置してください:
   $SUPPORT_DIR/models/exner-lm/
   (メニューバーの Exner IME アイコン →「モデル・設定フォルダーを開く…」からも開けます)
2. システム設定 → キーボード → テキスト入力 → 編集 →「＋」→ 日本語 →「Exner IME」を追加してください。
   (一覧に出ない場合は一度ログアウトして再ログインすると macOS に認識されます)
EOF
fi

if [[ "${1:-}" == "--pkg" ]]; then
  echo "==> 配布用アーカイブの作成 ($REPO_ROOT/dist)"
  STAGE="$REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64"
  rm -rf "$STAGE"
  mkdir -p "$STAGE/packaging/macos"
  cp -R "$APP_BUNDLE" "$STAGE/"
  cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$REPO_ROOT/README.md" "$REPO_ROOT/requirements.txt" "$STAGE/"
  [ -f "$REPO_ROOT/LICENSE" ] && cp "$REPO_ROOT/LICENSE" "$STAGE/"
  cp "$REPO_ROOT/packaging/macos/ExnerIMK.swift" "$REPO_ROOT/packaging/macos/Info.plist" "$REPO_ROOT/packaging/macos/build_macos.sh" "$STAGE/packaging/macos/"
  chmod +x "$STAGE/packaging/macos/build_macos.sh"

  cat > "$STAGE/install.sh" <<'EOF'
#!/usr/bin/env bash
exec "$(dirname "$0")/packaging/macos/build_macos.sh" --install "$@"
EOF
  chmod +x "$STAGE/install.sh"

  if [ -d "$REPO_ROOT/models/lm" ]; then
    mkdir -p "$STAGE/models"
    cp -R "$REPO_ROOT/models/lm" "$STAGE/models/"
  fi

  (cd "$REPO_ROOT/dist" && COPYFILE_DISABLE=1 tar -czf "exner-ime-$VERSION-macos-arm64.tar.gz" "exner-ime-$VERSION-macos-arm64")
  echo "作成完了: $REPO_ROOT/dist/exner-ime-$VERSION-macos-arm64.tar.gz"
fi

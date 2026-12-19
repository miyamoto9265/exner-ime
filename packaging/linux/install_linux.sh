#!/usr/bin/env bash
# Linux (Ubuntu 22.04/24.04・Debian・Fedora など IBus 環境) に Exner IME を導入するスクリプト。
# システムの Python パッケージは汚さず、~/.local/share/exner-ime/venv (--system-site-packages で python3-gi を共有) に導入する。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SHARE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/exner-ime"
VENV_DIR="$SHARE_DIR/venv"
LIBEXEC_DIR="$SHARE_DIR/libexec"
IBUS_COMP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/ibus/component"

echo "==> 1. IBus / PyGObject の確認"
PY_BIN=""
for cand in /usr/bin/python3 python3; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import gi; gi.require_version('IBus', '1.0'); from gi.repository import IBus" 2>/dev/null; then
    PY_BIN="$cand"
    break
  fi
done
if [[ -z "$PY_BIN" ]]; then
  echo "エラー: python3-gi または gir1.2-ibus-1.0 が見つかりません。" >&2
  echo "Ubuntu/Debian の場合: sudo apt-get install -y ibus python3-gi python3-venv gir1.2-ibus-1.0" >&2
  exit 1
fi
echo "    使用する Python: $("$PY_BIN" --version) ($PY_BIN)"

echo "==> 2. 仮想環境と依存パッケージの導入 ($VENV_DIR)"
mkdir -p "$SHARE_DIR" "$LIBEXEC_DIR" "$IBUS_COMP_DIR" "$SHARE_DIR/models/exner-lm"
"$PY_BIN" -m venv --system-site-packages "$VENV_DIR"
"$VENV_DIR/bin/pip" install --upgrade pip
"$VENV_DIR/bin/pip" install "mozcpy==0.3.0" "mecab-python3>=1.0.9" "numpy>=2.0" "onnxruntime>=1.20.1" "tokenizers>=0.21.0" "sentencepiece>=0.2.0"

echo "==> 3. Exner IME 本体の配置 ($SHARE_DIR/app)"
rm -rf "$SHARE_DIR/app"
mkdir -p "$SHARE_DIR/app"
cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$SHARE_DIR/app/"
[ -f "$REPO_ROOT/LICENSE" ] && cp "$REPO_ROOT/LICENSE" "$SHARE_DIR/app/"
if [ -d "$REPO_ROOT/models/lm" ]; then
  mkdir -p "$SHARE_DIR/app/models"
  cp -R "$REPO_ROOT/models/lm" "$SHARE_DIR/app/models/"
fi

cat > "$LIBEXEC_DIR/exner-ibus-launcher" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$SHARE_DIR/app/src:\${PYTHONPATH:-}"
exec "$VENV_DIR/bin/python3" "$SHARE_DIR/app/src/exner/ibus_main.py" "\$@"
EOF
chmod +x "$LIBEXEC_DIR/exner-ibus-launcher"

ICON_PATH="$SHARE_DIR/app/assets/app.png"
sed -e "s|__EXNER_LIBEXEC__|$LIBEXEC_DIR|g" \
    -e "s|__EXNER_ICON__|$ICON_PATH|g" \
    "$REPO_ROOT/packaging/linux/exner.xml.in" > "$IBUS_COMP_DIR/exner.xml"

# システム全体 (/usr/share/ibus/component) を参照するディストリビューション向けの案内
echo "==> 4. IBus キャッシュの更新"
if [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] && command -v ibus >/dev/null 2>&1; then
  ibus write-cache 2>/dev/null || true
  ibus restart 2>/dev/null || true
fi

cat <<EOF

導入が完了しました。
- Exner LM モデルの配置先: $SHARE_DIR/models/exner-lm/
  (model.int8.onnx, tokenizer.json, exner-lm.json をここに置くと自動で Exner LM が使われます)
- IBus が ~/.local/share/ibus/component を読まない環境では、次を 1 回実行してください:
  sudo cp "$IBUS_COMP_DIR/exner.xml" /usr/share/ibus/component/exner.xml && ibus restart
- 設定 → キーボード → 入力ソース から「日本語 (Exner IME)」を追加して選択してください。
EOF

#!/usr/bin/env bash
# Linux (x86_64) 用の Exner IME の .deb を作る: dist/exner-ime_<版>_amd64.deb
#
# 中身:
#   /usr/lib/exner-ime/python/         同梱の Python (python-build-standalone、uv で取得) と依存パッケージ
#   /usr/lib/exner-ime/app/            Exner IME 本体 (src・assets・同梱の並べ替えモデル models/lm)
#   /usr/lib/exner-ime/exner-daemon    変換の常駐プロセス (同梱の Python で exner.posix_ipc)
#   /usr/lib/exner-ime/exner-dict      ユーザー辞書の窓 (システムの python3 + GTK 3 で exner.dict_window。入力メニューから開く)
#   /usr/lib/exner-ime/ibus-engine-exner  IBus の窓口 (システムの python3 + python3-gi で exner.ibus_main)
#   /usr/share/ibus/component/exner.xml
#
# IBus の窓口だけをシステムの Python で動かし、変換は同梱の Python に任せるので、
# ディストリビューションの Python の版 (Ubuntu 22.04 の 3.10 など) に左右されない。
#
# 使い方: packaging/linux/build_deb.sh [--exner-lm DIR]
#   --exner-lm DIR  同梱する Exner LM (model.int8.onnx・tokenizer.json・exner-lm.json) の場所。
#                   既定は models/exner-lm。無ければ同梱せずに作る (Mozc の辞書と並べ替えモデルで動く)
# 前提: uv・dpkg-deb・インターネット (Python と PyPI の部品の取得)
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

VERSION="$(python3 -c "import sys; sys.path.insert(0, '$REPO_ROOT/src'); import exner; print(exner.__version__)")"
ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
WORK="$REPO_ROOT/build/deb"
ROOT="$WORK/root"
LIB="$ROOT/usr/lib/exner-ime"
OUT="$REPO_ROOT/dist/exner-ime_${VERSION}_${ARCH}.deb"

echo "==> Exner IME $VERSION の .deb ($ARCH) を作ります"
rm -rf "$WORK"
mkdir -p "$LIB/app" "$ROOT/DEBIAN" "$ROOT/usr/share/ibus/component" "$ROOT/usr/share/doc/exner-ime" \
         "$ROOT/usr/share/icons/hicolor/256x256/apps" "$REPO_ROOT/dist"

echo "==> 1. 同梱する Python $PY_VERSION"
command -v uv >/dev/null || { echo "エラー: uv が見つかりません (https://docs.astral.sh/uv/)" >&2; exit 1; }
UV_PYTHON_INSTALL_DIR="$WORK/uv-python" uv python install "$PY_VERSION" >/dev/null
PY_SRC="$(UV_PYTHON_INSTALL_DIR="$WORK/uv-python" uv python find --managed-python "$PY_VERSION")"
PY_HOME="$(realpath "$(dirname "$PY_SRC")/..")"
mkdir -p "$LIB/python"
cp -a "$PY_HOME/." "$LIB/python/"
rm -f "$LIB/python/lib/python$PY_VERSION/EXTERNALLY-MANAGED"
PY="$LIB/python/bin/python3"

echo "==> 2. 依存パッケージ (requirements.txt)"
"$PY" -m pip install --no-cache-dir --disable-pip-version-check --no-warn-script-location --root-user-action=ignore -q -r "$REPO_ROOT/requirements.txt"
# 配布物を小さくする: 使わない pip・テスト・IDLE などを外す
"$PY" -m pip uninstall -y -q pip 2>/dev/null || true
rm -rf "$LIB/python/lib/python$PY_VERSION/"{idlelib,ensurepip,lib2to3,turtledemo,test} \
       "$LIB/python/lib/python$PY_VERSION/site-packages/"*/tests "$LIB/python/share" "$LIB/python/include"
find "$LIB/python" -name "__pycache__" -type d -prune -exec rm -rf {} +

echo "==> 3. Exner IME 本体"
cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$LIB/app/"
find "$LIB/app" -name "__pycache__" -type d -prune -exec rm -rf {} +
cp "$REPO_ROOT/LICENSE" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$LIB/app/"
if [ -f "$REPO_ROOT/models/lm/model.onnx" ]; then
  mkdir -p "$LIB/app/models"
  cp -R "$REPO_ROOT/models/lm" "$LIB/app/models/"
else
  echo "    注意: models/lm (同梱の並べ替えモデル) がないので入れません (Mozc の辞書変換だけで動きます)"
fi
if [ -f "$EXNER_LM_DIR/exner-lm.json" ]; then
  echo "    Exner LM を同梱します ($EXNER_LM_DIR)"
  mkdir -p "$LIB/app/models/exner-lm"
  cp "$EXNER_LM_DIR"/{model.int8.onnx,tokenizer.json,exner-lm.json} "$LIB/app/models/exner-lm/"
  [ -f "$EXNER_LM_DIR/LICENSE.txt" ] && cp "$EXNER_LM_DIR/LICENSE.txt" "$LIB/app/models/exner-lm/"
else
  echo "    注意: Exner LM ($EXNER_LM_DIR) がないので入れません"
fi
# 同梱の Python で一度コンパイルしておく (初回の起動を速くする。消すときは postrm で一緒に消える)
"$PY" -m compileall -q "$LIB/app/src" "$LIB/python/lib" >/dev/null || true

echo "==> 4. 起動スクリプトと IBus の登録"
cat > "$LIB/exner-daemon" <<'SH'
#!/bin/sh
# Exner IME の変換の常駐プロセス。IBus の窓口が必要なときに起こす。
export PYTHONPATH=/usr/lib/exner-ime/app/src
exec /usr/lib/exner-ime/python/bin/python3 -s -m exner.posix_ipc "$@"
SH
cat > "$LIB/exner-dict" <<'SH'
#!/bin/sh
# ユーザー辞書の窓。IBus の入力メニューの「ユーザー辞書…」から開く (読み書きは常駐プロセスに頼む)。
# IBus の窓口と同じくシステムの python3 + GTK 3 で動く (同梱の Python の Tk は日本語の字形を出せない)。
export PYTHONPATH=/usr/lib/exner-ime/app/src
exec /usr/bin/python3 -s -m exner.dict_window "$@"
SH
cat > "$LIB/ibus-engine-exner" <<'SH'
#!/bin/sh
# IBus から起動される Exner IME の窓口。キーは常駐プロセス (exner-daemon) に渡す。
export PYTHONPATH=/usr/lib/exner-ime/app/src
exec /usr/bin/python3 -s -m exner.ibus_main --ibus --daemon /usr/lib/exner-ime/exner-daemon "$@"
SH
chmod 755 "$LIB/exner-daemon" "$LIB/exner-dict" "$LIB/ibus-engine-exner"
cp "$REPO_ROOT/assets/app.png" "$ROOT/usr/share/icons/hicolor/256x256/apps/exner-ime.png" 2>/dev/null || true
sed -e "s|__EXNER_LIBEXEC__/exner-ibus-launcher --ibus|/usr/lib/exner-ime/ibus-engine-exner|" \
    -e "s|__EXNER_ICON__|/usr/share/icons/hicolor/256x256/apps/exner-ime.png|" \
    -e "s|<version>[^<]*</version>|<version>$VERSION</version>|" \
    "$REPO_ROOT/packaging/linux/exner.xml.in" > "$ROOT/usr/share/ibus/component/exner.xml"

{
  echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
  echo "Upstream-Name: Exner IME"
  echo "Source: https://exner.jp"
  echo
  echo "Files: *"
  echo "License: MIT (/usr/lib/exner-ime/app/LICENSE)"
  echo "Comment: 同梱のソフトウェアとデータのライセンスは /usr/lib/exner-ime/app/THIRD_PARTY_NOTICES.txt"
} > "$ROOT/usr/share/doc/exner-ime/copyright"

echo "==> 5. パッケージの情報"
SIZE_KB="$(du -sk "$ROOT/usr" | cut -f1)"
sed -e "s|__VERSION__|$VERSION|" -e "s|__ARCH__|$ARCH|" -e "s|__SIZE__|$SIZE_KB|" \
    "$REPO_ROOT/packaging/linux/deb/control.in" > "$ROOT/DEBIAN/control"
for f in postinst prerm postrm; do
  install -m 755 "$REPO_ROOT/packaging/linux/deb/$f" "$ROOT/DEBIAN/$f"
done

find "$ROOT" -type d -exec chmod 755 {} +
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT" >/dev/null
echo "作成完了: $OUT ($(du -h "$OUT" | cut -f1))"

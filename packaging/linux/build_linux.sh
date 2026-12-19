#!/usr/bin/env bash
# Linux 配布用アーカイブ dist/exner-ime-<版>-linux.tar.gz を作成する。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VERSION="$(python3 -c "import sys; sys.path.insert(0, '$REPO_ROOT/src'); import exner; print(exner.__version__)")"
STAGE="$REPO_ROOT/dist/exner-ime-$VERSION-linux"

echo "==> Exner IME $VERSION (Linux) 配布アーカイブを作成中"
rm -rf "$STAGE"
mkdir -p "$STAGE/packaging/linux"

cp -R "$REPO_ROOT/src" "$REPO_ROOT/assets" "$REPO_ROOT/THIRD_PARTY_NOTICES.txt" "$REPO_ROOT/README.md" "$REPO_ROOT/requirements.txt" "$STAGE/"
[ -f "$REPO_ROOT/LICENSE" ] && cp "$REPO_ROOT/LICENSE" "$STAGE/"
cp "$REPO_ROOT/packaging/linux/exner.xml.in" "$REPO_ROOT/packaging/linux/install_linux.sh" "$STAGE/packaging/linux/"
chmod +x "$STAGE/packaging/linux/install_linux.sh"

# 展開直後に ./install.sh で導入できるようにトップレベルにもラッパーを置く
cat > "$STAGE/install.sh" <<'EOF'
#!/usr/bin/env bash
exec "$(dirname "$0")/packaging/linux/install_linux.sh" "$@"
EOF
chmod +x "$STAGE/install.sh"

if [ -d "$REPO_ROOT/models/lm" ]; then
  mkdir -p "$STAGE/models"
  cp -R "$REPO_ROOT/models/lm" "$STAGE/models/"
fi

(cd "$REPO_ROOT/dist" && tar -czf "exner-ime-$VERSION-linux.tar.gz" "exner-ime-$VERSION-linux")
echo "作成完了: $REPO_ROOT/dist/exner-ime-$VERSION-linux.tar.gz"

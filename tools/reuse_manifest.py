"""小さい更新のために、版をまたいで使い回す大きいファイル(AI モデルと辞書)の一覧 reuse.json を作る。

ビルドのとき、PyInstaller が作ったフォルダー(Windows は dist\\ExnerIME\\_internal)に対して動かす:
  python tools/reuse_manifest.py build/pyinstaller/dist/ExnerIME/_internal --iss build/inno/reuse
    → _internal/reuse.json            {"schema": 1, "id": "<64 桁>", "files": {"models/exner-lm/model.int8.onnx": "<sha256>", ...}}
    → build/inno/reuse-files.iss      更新用インストーラーの [Files](前の版のフォルダーから写す)
    → build/inno/reuse-code.iss       更新用インストーラーの [Code](写す前に前の版のファイルを確かめる)
id は「相対パスと SHA-256 の組の一覧」の SHA-256。モデルや辞書が 1 つでも変われば id が変わり、
古い版には小さい更新を出さない(updater.py が手元の reuse.json の id と比べる)。
"""
import argparse
import hashlib
import json
import os

# 使い回すもの(_internal からの相対パス)。ここに無いものは更新用インストーラーにも毎回入れる
REUSE_DIRS = ("models/exner-lm", "models/lm", "mozcpy/dic")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(internal):
    files = {}
    for d in REUSE_DIRS:
        top = os.path.join(internal, *d.split("/"))
        if not os.path.isdir(top):
            raise SystemExit(f"見つかりません: {top}")
        for root, _, names in os.walk(top):
            for n in names:
                p = os.path.join(root, n)
                files[os.path.relpath(p, internal).replace(os.sep, "/")] = sha256(p)
    files = dict(sorted(files.items()))
    ident = hashlib.sha256("".join(f"{k}\t{v}\n" for k, v in files.items()).encode()).hexdigest()
    return {"schema": 1, "id": ident, "files": files}


def iss_files(m):
    """前の版の _internal(OldInternal)から新しい版のフォルダーへ写す [Files] の行。"""
    out = ["; tools/reuse_manifest.py が作る。手で直さない", "[Files]"]
    for rel in m["files"]:
        sub = os.path.dirname(rel).replace("/", "\\")
        out.append(f'Source: "{{code:OldInternal}}\\{rel.replace("/", chr(92))}"; '
                   f'DestDir: "{{app}}\\{{#DllDir}}\\_internal\\{sub}"; Flags: external ignoreversion')
    return "\n".join(out) + "\n"


def iss_code(m):
    """[Code] の中に入れる、前の版のファイルを確かめる関数。"""
    out = ["// tools/reuse_manifest.py が作る。手で直さない",
           "function ReuseFilesOk(Dir: String): Boolean;", "begin", "  Result := True;"]
    for rel, sha in m["files"].items():
        p = rel.replace("/", "\\")
        out.append(f"  if Result then Result := ReuseFileOk(Dir + '\\{p}', '{sha}');")
    out += ["end;", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("internal", help="PyInstaller のフォルダーの _internal")
    ap.add_argument("--iss", help="Inno Setup 用の include を <これ>-files.iss・<これ>-code.iss に書く")
    a = ap.parse_args()
    m = build(a.internal)
    with open(os.path.join(a.internal, "reuse.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
        f.write("\n")
    if a.iss:
        os.makedirs(os.path.dirname(os.path.abspath(a.iss)), exist_ok=True)
        with open(a.iss + "-files.iss", "w", encoding="utf-8-sig") as f:
            f.write(iss_files(m))
        with open(a.iss + "-code.iss", "w", encoding="utf-8-sig") as f:
            f.write(iss_code(m))
    print(f"reuse id {m['id']}（{len(m['files'])} ファイル）")


if __name__ == "__main__":
    main()

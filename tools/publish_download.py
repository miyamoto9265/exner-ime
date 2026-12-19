"""インストーラーを exner.jp のダウンロードの置き場に上げ、「最新の版の案内」(latest.json)を書き換える。

置き場(S3 の download/ の下、CloudFront 経由で https://exner.jp/download/ に出る):
  download/<版>/<ファイル名>   インストーラー本体(中身は変えない。1 年キャッシュ)
  download/latest.json        案内(5 分キャッシュ)。形は src/exner/updater.py の冒頭に書いてある

使い方(AWS の権限がある環境で。aws CLI を使う):
  python tools/publish_download.py --bucket <S3 バケット> --distribution <CloudFront ID> \\
      dist/exner-ime-1.0.0-setup.exe dist/exner-ime-1.0.0-macos-arm64.dmg dist/exner-ime_1.0.0_amd64.deb

  - 同じ版の案内がすでにあれば、渡さなかった OS の行は残す(OS ごとに別の日に上げられる)。
  - 違う版を上げると、案内はその版だけになる(古い版の OS の行は消える。ファイルは残る)。
  - --prefix download/test/ で試験用の置き場に上げる(本番の latest.json は変えない)。
  - --dry-run で上げずに案内だけ表示する。
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

SITE = "https://exner.jp/"
KINDS = [  # (ファイル名, 案内のキー, Content-Type)
    (re.compile(r"^exner-ime-(\d+\.\d+\.\d+)-setup\.exe$"), "windows-x64", "application/vnd.microsoft.portable-executable"),
    (re.compile(r"^exner-ime-(\d+\.\d+\.\d+)-macos-arm64\.dmg$"), "macos-arm64", "application/x-apple-diskimage"),
    (re.compile(r"^exner-ime_(\d+\.\d+\.\d+)_amd64\.deb$"), "linux-amd64", "application/vnd.debian.binary-package"),
]


def kind_of(name):
    for pat, key, ctype in KINDS:
        m = pat.match(name)
        if m:
            return m.group(1), key, ctype
    raise SystemExit(f"知らない形のファイル名です: {name}")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def aws(*args, capture=False, tries=3):
    """aws CLI を呼ぶ。大きいファイルの s3 cp は 1 回目に失敗することがあったので、3 回まで試す。"""
    for i in range(tries):
        r = subprocess.run(["aws", *args], capture_output=capture, text=True)
        if r.returncode == 0 or capture:
            return r
        print(f"aws {args[0]} {args[1]} が失敗（{i + 1} 回目）", file=sys.stderr)
    raise SystemExit(f"aws {' '.join(args[:2])} が {tries} 回とも失敗しました")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--distribution", required=True)
    ap.add_argument("--prefix", default="download/")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    prefix = a.prefix.strip("/") + "/"

    entries, versions = {}, set()
    for path in a.files:
        name = os.path.basename(path)
        version, key, ctype = kind_of(name)
        versions.add(version)
        entries[key] = (path, name, ctype, {"url": f"{SITE}{prefix}{version}/{name}", "size": os.path.getsize(path),
                                            "sha256": sha256(path)})
    if len(versions) != 1:
        raise SystemExit(f"版がそろっていません: {sorted(versions)}")
    version = versions.pop()

    old = {}
    r = aws("s3", "cp", f"s3://{a.bucket}/{prefix}latest.json", "-", capture=True)
    if r.returncode == 0:
        old = json.loads(r.stdout)
    files = dict(old.get("files") or {}) if old.get("version") == version else {}
    files.update({k: v[3] for k, v in entries.items()})
    manifest = {"schema": 1, "version": version,
                "date": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat(),
                "files": dict(sorted(files.items()))}
    text = json.dumps(manifest, ensure_ascii=False, indent=1) + "\n"
    print(text)
    if a.dry_run:
        return

    for key, (path, name, ctype, _) in entries.items():
        aws("s3", "cp", path, f"s3://{a.bucket}/{prefix}{version}/{name}", "--content-type", ctype,
            "--cache-control", "public, max-age=31536000, immutable")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        f.write(text)
    try:
        aws("s3", "cp", f.name, f"s3://{a.bucket}/{prefix}latest.json",
            "--content-type", "application/json; charset=utf-8", "--cache-control", "public, max-age=300")
    finally:
        os.remove(f.name)
    aws("cloudfront", "create-invalidation", "--distribution-id", a.distribution, "--paths", f"/{prefix}latest.json")
    print(f"上げました: {SITE}{prefix}latest.json", file=sys.stderr)


if __name__ == "__main__":
    main()

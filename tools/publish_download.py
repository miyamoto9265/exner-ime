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

Cloudflare R2 にも上げる(--r2-bucket exner-download):
  インストーラー本体を R2 にも置く。exner.jp は download/<版>/<ファイル> を https://dl.xoughn.com/<版>/<ファイル> へ
  302 で転送する(CloudFront の viewer-request 関数、exner-ime-internal tools/site/r2_redirect.js)。
  案内の URL は exner.jp のまま(配布済みの updater.py は exner.jp/download/ で始まる URL しか受け付けないため)。
  R2 の鍵は prefix から download/ を取ったもの(download/test/ なら test/<版>/<ファイル>)。
  R2 の S3 互換 API の鍵は環境変数 R2_ACCESS_KEY_ID・R2_SECRET_ACCESS_KEY・R2_ENDPOINT
  (https://<Cloudflare のアカウント ID>.r2.cloudflarestorage.com)から読む。上げたあと公開の住所から大きさを確かめ、
  合わなければ latest.json を書き換えずに止める。S3 にも同じファイルを上げる(転送をやめればすぐ戻せる)。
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
import urllib.request

SITE = "https://exner.jp/"
R2_PUBLIC = "https://dl.xoughn.com/"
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


def r2_env():
    """R2 用に aws CLI へ渡す環境変数。AWS の鍵は R2 の鍵に置き換える。"""
    miss = [k for k in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT") if not os.environ.get(k)]
    if miss:
        raise SystemExit(f"R2 の環境変数がありません: {', '.join(miss)}")
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_") or k == "AWS_CA_BUNDLE"}
    env.update(AWS_ACCESS_KEY_ID=os.environ["R2_ACCESS_KEY_ID"], AWS_SECRET_ACCESS_KEY=os.environ["R2_SECRET_ACCESS_KEY"],
               AWS_DEFAULT_REGION="auto", AWS_REQUEST_CHECKSUM_CALCULATION="WHEN_REQUIRED",
               AWS_RESPONSE_CHECKSUM_VALIDATION="WHEN_REQUIRED")
    return env


def public_size(url):
    """公開の住所に HEAD を送り、Content-Length を返す。取れなければ None。"""
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Exner-publish"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return int(r.headers.get("Content-Length") or -1)
    except Exception as e:
        print(f"{url} を確かめられません: {e}", file=sys.stderr)
        return None


def aws(*args, capture=False, tries=3, env=None):
    """aws CLI を呼ぶ。大きいファイルの s3 cp は 1 回目に失敗することがあったので、3 回まで試す。"""
    for i in range(tries):
        r = subprocess.run(["aws", *args], capture_output=capture, text=True, env=env)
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
    ap.add_argument("--r2-bucket", help="Cloudflare R2 にも上げる(例 exner-download)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    prefix = a.prefix.strip("/") + "/"
    if a.r2_bucket and not prefix.startswith("download/"):
        raise SystemExit("--r2-bucket は download/ の下の prefix でだけ使えます")
    r2 = r2_env() if a.r2_bucket and not a.dry_run else None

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
        if a.r2_bucket:
            r2_key = f"{prefix.removeprefix('download/')}{version}/{name}"
            aws("s3", "cp", path, f"s3://{a.r2_bucket}/{r2_key}", "--endpoint-url", os.environ["R2_ENDPOINT"],
                "--content-type", ctype, "--cache-control", "public, max-age=31536000, immutable", env=r2)
            got, want = public_size(R2_PUBLIC + r2_key), os.path.getsize(path)
            if got != want:
                raise SystemExit(f"{R2_PUBLIC}{r2_key} の大きさが合いません({got} ≠ {want})。latest.json は変えていません")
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

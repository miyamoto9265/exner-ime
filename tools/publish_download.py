"""インストーラーを exner.jp のダウンロードの置き場に上げ、「最新の版の案内」(latest.json)を書き換える。

置き場(S3 の download/ の下、CloudFront 経由で https://exner.jp/download/ に出る):
  download/<版>/<ファイル名>   インストーラー本体(中身は変えない。1 年キャッシュ)
  download/latest.json        案内(5 分キャッシュ)。形は src/exner/updater.py の冒頭に書いてある
  download/versions.json      これまでの版の一覧(新しい順、最新版も含む)。ページの「過去のバージョン」が読む。
                              上げるたびにこの道具が足すので、手で書き足さない。updater.py は読まない

使い方(AWS の権限がある環境で。aws CLI を使う):
  python tools/publish_download.py --bucket <S3 バケット> --distribution <CloudFront ID> \\
      dist/exner-ime-1.0.0-setup.exe dist/exner-ime-1.0.0-macos-arm64.dmg dist/exner-ime_1.0.0_amd64.deb

  - 同じ版の案内がすでにあれば、渡さなかった OS の行は残す(OS ごとに別の日に上げられる)。
  - 違う版を上げると、案内はその版だけになる(古い版の OS の行は消える。ファイルは残る)。
  - --prefix download/test/ で試験用の置き場に上げる(本番の latest.json は変えない)。
  - --dry-run で上げずに案内だけ表示する。

小さい更新(自動更新用、Windows):
  build.ps1 が作る exner-ime-<版>-update.exe も一緒に渡す。横にある exner-ime-<版>-update.reuse.json の id を
  "requires" として、案内の files["windows-x64"]["update"] に載せる(形は src/exner/updater.py の冒頭)。
  - 全部入りと同じ回に渡すのが基本。update だけ渡すときは、同じ版の全部入りが案内に載っていること。
  - 全部入りだけを上げ直すと、その OS の update は案内から消す(別のビルドの組み合わせを出さないため)。
  1.1.0 までの Exner は update を読まないので、これまでどおり全部入りを取る。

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
UPDATES = [  # 小さい更新(ファイル名, 案内のキー, Content-Type)
    (re.compile(r"^exner-ime-(\d+\.\d+\.\d+)-update\.exe$"), "windows-x64", "application/vnd.microsoft.portable-executable"),
]


def kind_of(name):
    """(版, 案内のキー, Content-Type, 小さい更新か)"""
    for kinds, is_update in ((KINDS, False), (UPDATES, True)):
        for pat, key, ctype in kinds:
            m = pat.match(name)
            if m:
                return m.group(1), key, ctype, is_update
    raise SystemExit(f"知らない形のファイル名です: {name}")


def reuse_id(path):
    """exner-ime-<版>-update.exe の横の .reuse.json(build.ps1 が置く)から id を読む。"""
    side = os.path.splitext(path)[0] + ".reuse.json"
    try:
        with open(side, encoding="utf-8") as f:
            ident = json.load(f)["id"]
    except (OSError, ValueError, KeyError) as e:
        raise SystemExit(f"{side} を読めません({e})。build.ps1 が update.exe と一緒に作ります")
    if not re.match(r"^[0-9a-f]{64}$", ident or ""):
        raise SystemExit(f"{side} の id の形が違います")
    return ident


def merge(old, version, full, updates, date):
    """前の案内 old に、今回の全部入り full {key: entry} と小さい更新 updates {key: entry} を足した案内を返す。"""
    files = {k: dict(v) for k, v in (old.get("files") or {}).items()} if old.get("version") == version else {}
    for k, v in full.items():
        files[k] = dict(v)  # 全部入りを上げ直したら、前の update は落とす
    for k, v in updates.items():
        if k not in files:
            raise SystemExit(f"{k} の全部入りが案内にありません。update.exe は全部入りと一緒に上げてください")
        files[k]["update"] = v
    return {"schema": 1, "version": version, "date": date, "files": dict(sorted(files.items()))}


def merge_versions(old, manifest):
    """版の一覧 old に、案内 manifest の版を足した一覧を返す(同じ版は置き換え、新しい順)。日付は最初に上げた日のまま。"""
    rows = {v["version"]: v for v in old.get("versions") or []}
    version = manifest["version"]
    rows[version] = {"version": version, "date": rows.get(version, manifest)["date"],
                     "files": {k: {"url": f["url"], "size": f["size"]} for k, f in manifest["files"].items()}}
    order = sorted(rows, key=lambda v: tuple(map(int, v.split("."))), reverse=True)
    return {"schema": 1, "versions": [rows[v] for v in order]}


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


def read_json(bucket, key):
    """S3 の JSON を読む。まだ無ければ {}。読めないだけのとき(通信の失敗など)は、一覧を消さないよう止める。"""
    r = aws("s3", "cp", f"s3://{bucket}/{key}", "-", capture=True)
    if r.returncode == 0:
        return json.loads(r.stdout)
    if "404" in r.stderr or "NoSuchKey" in r.stderr:
        return {}
    raise SystemExit(f"{key} を読めません: {r.stderr.strip()}")


def put_json(bucket, key, text):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        f.write(text)
    try:
        aws("s3", "cp", f.name, f"s3://{bucket}/{key}",
            "--content-type", "application/json; charset=utf-8", "--cache-control", "public, max-age=300")
    finally:
        os.remove(f.name)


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

    uploads, full, updates, versions = [], {}, {}, set()
    for path in a.files:
        name = os.path.basename(path)
        version, key, ctype, is_update = kind_of(name)
        versions.add(version)
        entry = {"url": f"{SITE}{prefix}{version}/{name}", "size": os.path.getsize(path), "sha256": sha256(path)}
        if is_update:
            entry["requires"] = reuse_id(path)
        (updates if is_update else full)[key] = entry
        uploads.append((path, name, ctype))
    if len(versions) != 1:
        raise SystemExit(f"版がそろっていません: {sorted(versions)}")
    version = versions.pop()

    manifest = merge(read_json(a.bucket, f"{prefix}latest.json"), version, full, updates,
                     datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat())
    text = json.dumps(manifest, ensure_ascii=False, indent=1) + "\n"
    versions_list = merge_versions(read_json(a.bucket, f"{prefix}versions.json"), manifest)
    print(text)
    print("版の一覧:", " ".join(v["version"] for v in versions_list["versions"]), file=sys.stderr)
    if a.dry_run:
        return

    for path, name, ctype in uploads:
        aws("s3", "cp", path, f"s3://{a.bucket}/{prefix}{version}/{name}", "--content-type", ctype,
            "--cache-control", "public, max-age=31536000, immutable")
        if a.r2_bucket:
            r2_key = f"{prefix.removeprefix('download/')}{version}/{name}"
            aws("s3", "cp", path, f"s3://{a.r2_bucket}/{r2_key}", "--endpoint-url", os.environ["R2_ENDPOINT"],
                "--content-type", ctype, "--cache-control", "public, max-age=31536000, immutable", env=r2)
            got, want = public_size(R2_PUBLIC + r2_key), os.path.getsize(path)
            if got != want:
                raise SystemExit(f"{R2_PUBLIC}{r2_key} の大きさが合いません({got} ≠ {want})。latest.json は変えていません")
    # 案内が先。逆にすると、新しい版が一瞬「過去のバージョン」に出る
    put_json(a.bucket, f"{prefix}latest.json", text)
    put_json(a.bucket, f"{prefix}versions.json", json.dumps(versions_list, ensure_ascii=False, indent=1) + "\n")
    aws("cloudfront", "create-invalidation", "--distribution-id", a.distribution, "--paths",
        f"/{prefix}latest.json", f"/{prefix}versions.json")
    print(f"上げました: {SITE}{prefix}latest.json", file=sys.stderr)


if __name__ == "__main__":
    main()

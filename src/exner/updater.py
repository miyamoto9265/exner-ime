"""新しい版があるかを確かめ、あればインストーラーを取ってくる。

Exner が通信するのはここだけ。送るもの・送らないもの(README と設定の画面にも同じことを書く):
  - 確かめる: exner.jp の「最新の版の案内」(download/latest.json)を 1 回取ってくる(GET、1 日 1 回まで)。
    送るのは HTTPS の決まりで付く情報(接続元の IP アドレス)と、User-Agent「Exner-IME」だけ。
    入力した文章・辞書・設定・版の番号・PC の識別子は送らない。
  - 更新する: 本人が「更新する」を押したときだけ、案内に書かれたインストーラーを exner.jp から取ってくる。
    案内に書かれた SHA-256 と合わなければ使わない。
    手元の AI モデルと辞書(reuse.json に載せたもの)が新しい版と同じなら、それを含まない小さい更新用の
    インストーラー("update")を取る。手元のファイルが合わない・取れないときは、これまでどおり全部入りを取る。
設定の「更新を自動で確かめる」をオフにすると、確かめることもしない。

案内(latest.json)の形は Windows・macOS・Linux で共通:
  {"schema": 1, "version": "1.0.1", "date": "2026-12-20",
   "files": {"windows-x64": {"url": "https://exner.jp/download/1.0.1/exner-ime-1.0.1-setup.exe",
                             "size": 123, "sha256": "..."},
             "macos-arm64": {...}, "linux-amd64": {...}}}
呼ぶ側が自分の OS のキー(windows-x64 など)を渡す。キーが無い OS には更新を出さない。

小さい更新(1.2.0 から。1.1.0 までの updater は知らないキーを読まないので、全部入りを取る):
  "windows-x64": {"url": ..., "size": ..., "sha256": ...,            ← 全部入り(新規インストールと古い版用)
                  "update": {"url": ".../exner-ime-1.2.0-update.exe", "size": ..., "sha256": ...,
                             "requires": "<reuse の id>"}}           ← モデルと辞書を手元から写すインストーラー
  reuse の id は、インストールした中の reuse.json(tools/reuse_manifest.py がビルドのときに作る)の "id"。
  手元の reuse.json の id が requires と同じで、載っているファイルの SHA-256 が全部合うときだけ update を使う。
"""
import hashlib
import json
import logging
import os
import re
import tempfile
import urllib.request

from . import __version__
from .config import resource_path

log = logging.getLogger(__name__)

SITE = "https://exner.jp/download/"
MANIFEST = SITE + "latest.json"
HEADERS = {"User-Agent": "Exner-IME"}
WINDOWS = "windows-x64"
TIMEOUT = 15


def parse_version(text):
    """"v1.2.3" や "1.2.3" を (1, 2, 3) に。読めなければ None。"""
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", (text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def newer(manifest, current=__version__, key=WINDOWS):
    """案内(latest.json)が今の版より新しく、この OS のインストーラーが載っていれば {version, url, size, sha256, name}。"""
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        return None
    v, cur = parse_version(manifest.get("version")), parse_version(current)
    if not v or not cur or v <= cur:
        return None
    f = (manifest.get("files") or {}).get(key)
    if not isinstance(f, dict):
        return None
    url, sha = f.get("url") or "", (f.get("sha256") or "").lower()
    if not url.startswith(SITE):
        return None  # exner.jp の置き場以外からは取ってこない
    name = url.rsplit("/", 1)[-1]
    if not re.match(r"^[\w.-]+$", name):
        return None
    info = {"version": ".".join(map(str, v)), "url": url, "size": f.get("size"),
            "sha256": sha if re.match(r"^[0-9a-f]{64}$", sha) else None, "name": name}
    patch = _patch(f.get("update"))
    if patch:
        info["patch"] = patch
    return info


def _patch(u):
    """案内の "update"(小さい更新)を確かめて {url, size, sha256, name, requires}。使えなければ None。"""
    if not isinstance(u, dict):
        return None
    url, sha, req = u.get("url") or "", (u.get("sha256") or "").lower(), u.get("requires") or ""
    name = url.rsplit("/", 1)[-1]
    if (not url.startswith(SITE) or not re.match(r"^[\w.-]+$", name) or not re.match(r"^[0-9a-f]{64}$", sha)
            or not re.match(r"^[0-9a-f]{64}$", req)):
        return None
    return {"url": url, "size": u.get("size"), "sha256": sha, "name": name, "requires": req}


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def can_reuse(requires, manifest_path=None):
    """手元の reuse.json の id が requires と同じで、載っているファイルが全部そろって中身も合えば True。"""
    path = manifest_path or resource_path("reuse.json")
    try:
        with open(path, encoding="utf-8") as fp:
            m = json.load(fp)
        if m.get("schema") != 1 or m.get("id") != requires or not m.get("files"):
            return False
        base = os.path.dirname(path)
        for rel, sha in m["files"].items():
            if ".." in rel.replace("\\", "/").split("/"):
                return False
            if file_sha256(os.path.join(base, *rel.split("/"))) != sha:
                log.info("update: local file differs, full installer is used")
                return False
        return True
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def check(key=WINDOWS):
    """新しい版があれば newer() の形で返す。無ければ None。つながらないときは OSError。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(MANIFEST, headers=HEADERS), timeout=TIMEOUT) as r:
            return newer(json.load(r), key=key)
    except (OSError, ValueError) as e:  # つながらないのは普通のこと。中身は記録しない
        log.info("update check failed: %s", type(e).__name__)
        raise OSError("update check failed") from None


def download(info, progress=lambda done, total: None, reuse=can_reuse):
    """インストーラーを一時フォルダーに取ってきて、確かめたうえで場所を返す。合わなければ None。
    小さい更新が使えればそれを取り、取れなければ全部入りを取り直す。"""
    patch = info.get("patch")
    if patch and reuse(patch["requires"]):
        path = _fetch(patch, progress)
        if path:
            return path
        log.info("update: small installer failed, falling back to the full one")
    return _fetch(info, progress)


def _fetch(info, progress):
    if not info.get("url") or not info.get("sha256"):
        return None  # 確かめられないものは使わない
    path = os.path.join(tempfile.gettempdir(), info["name"])
    h, done = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(urllib.request.Request(info["url"], headers=HEADERS),
                                    timeout=TIMEOUT) as r, open(path, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                progress(done, info.get("size") or 0)
    except Exception as e:
        log.info("update download failed: %s", type(e).__name__)
        return None
    if h.hexdigest().lower() != info["sha256"].lower():
        log.warning("update download: checksum mismatch")
        try:
            os.remove(path)
        except OSError:
            pass
        return None
    return path

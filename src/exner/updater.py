"""新しい版があるかを確かめ、あればインストーラーを取ってきて起動する(Windows)。

Exner が通信するのはここだけ。送るもの・送らないもの(README と設定の画面にも同じことを書く):
  - 確かめる: GitHub の公開 API に「最新のリリース」を 1 回聞く(GET、1 日 1 回まで)。
    送るのは HTTPS の決まりで付く情報(接続元の IP アドレス)と、User-Agent「Exner-IME」だけ。
    入力した文章・辞書・設定・版の番号・PC の識別子は送らない。
  - 更新する: 本人が「更新する」を押したときだけ、そのリリースの setup.exe を取ってくる。
    GitHub が示す SHA-256 と合わなければ使わない。
設定の「更新を自動で確かめる」をオフにすると、確かめることもしない。
"""
import hashlib
import json
import logging
import os
import re
import tempfile
import urllib.request

from . import __version__

log = logging.getLogger(__name__)

LATEST = "https://api.github.com/repos/miyamoto9265/exner-ime/releases/latest"
HEADERS = {"User-Agent": "Exner-IME", "Accept": "application/vnd.github+json"}
ASSET = re.compile(r"^exner-ime-[\d.]+-setup\.exe$")
TIMEOUT = 15


def parse_version(text):
    """"v1.2.3" や "1.2.3" を (1, 2, 3) に。読めなければ None。"""
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", (text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def newer(release, current=__version__):
    """GitHub のリリース(JSON)が今の版より新しく、インストーラーが付いていれば {version, url, size, sha256}。"""
    if release.get("draft") or release.get("prerelease"):
        return None
    v, cur = parse_version(release.get("tag_name")), parse_version(current)
    if not v or not cur or v <= cur:
        return None
    for a in release.get("assets") or []:
        if ASSET.match(a.get("name", "")):
            digest = a.get("digest") or ""
            sha = digest[7:] if digest.startswith("sha256:") else None
            return {"version": ".".join(map(str, v)), "url": a.get("browser_download_url"), "size": a.get("size"),
                    "sha256": sha, "name": a["name"]}
    return None


def check():
    """新しい版があれば newer() の形で返す。無ければ None。つながらないときは OSError。"""
    try:
        with urllib.request.urlopen(urllib.request.Request(LATEST, headers=HEADERS), timeout=TIMEOUT) as r:
            return newer(json.load(r))
    except (OSError, ValueError) as e:  # つながらないのは普通のこと。中身は記録しない
        log.info("update check failed: %s", type(e).__name__)
        raise OSError("update check failed") from None


def download(info, progress=lambda done, total: None):
    """インストーラーを一時フォルダーに取ってきて、確かめたうえで場所を返す。合わなければ None。"""
    if not info.get("url") or not info.get("sha256"):
        return None  # 確かめられないものは使わない
    path = os.path.join(tempfile.gettempdir(), info["name"])
    h, done = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(urllib.request.Request(info["url"], headers={"User-Agent": "Exner-IME"}),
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

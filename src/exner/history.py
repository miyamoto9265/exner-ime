"""変換の記録(開発用)。1 回の入力(打ち始めから確定・取り消しまで)を 1 行の JSON にして、この PC の
%LOCALAPPDATA%\\Exner IME\\history\\YYYY-MM-DD.jsonl に足していく。外部には送らない。

入力した文章そのもの(読み・候補・確定した文字・文書の文脈)を残すので、公開版では既定で切ること
(設定 history_enabled)。tools/exner_history_stats.py で集計する。
"""
import ctypes
import json
import logging
import os
import queue
import threading
import time
from ctypes import wintypes

from . import __version__
from .config import LOCAL

log = logging.getLogger(__name__)

HISTORY_DIR = os.path.join(LOCAL, "history")
MAX_CANDS = 20  # 文節ごとに残す候補の数(表示の順)
MAX_PROBS = 10  # 並べ替えの確率を残す候補の数(確率の高い順)
SCHEMA = 1


def app_name(client):
    """client(「プロセス id:スレッド id」)から、アプリの exe の名前を引く。分からなければ None。"""
    try:
        pid = int(client.split(":")[0])
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(h)
    except (ValueError, AttributeError, OSError):
        pass
    return None


def window_title():
    """いま前にあるウィンドウの題名(文書名やサイト名が分かる)。分からなければ None。"""
    try:
        u32 = ctypes.windll.user32
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(u32.GetForegroundWindow(), buf, 512)
        return buf.value
    except (AttributeError, OSError):
        return None


class History:
    """書き込みは専用のスレッドで行い、キー処理を待たせない。"""

    def __init__(self, directory=HISTORY_DIR, enabled=lambda: True):
        self.directory, self.enabled = directory, enabled
        self.q = queue.Queue()
        self.apps = {}  # client → exe の名前(引くのは 1 回だけ)
        threading.Thread(target=self.writer, daemon=True, name="exner-history").start()

    def app(self, client):
        if client not in self.apps:
            self.apps[client] = app_name(client) if client else None
            if len(self.apps) > 500:
                self.apps.pop(next(iter(self.apps)))
        return self.apps[client]

    def write(self, record):
        if not self.enabled():
            return
        record.setdefault("v", __version__)
        record.setdefault("schema", SCHEMA)
        self.q.put(record)

    def writer(self):
        while True:
            record = self.q.get()
            try:
                os.makedirs(self.directory, exist_ok=True)
                path = os.path.join(self.directory, time.strftime("%Y-%m-%d") + ".jsonl")
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            except Exception:
                log.exception("could not write history")

    def flush(self, timeout=2.0):
        """テスト用: 待っている書き込みが終わるまで待つ。"""
        end = time.time() + timeout
        while not self.q.empty() and time.time() < end:
            time.sleep(0.01)
        time.sleep(0.05)


def segment_record(seg):
    probs = None
    if seg.probs:
        probs = dict(sorted(seg.probs.items(), key=lambda kv: -kv[1])[:MAX_PROBS])
        probs = {c: round(p, 4) for c, p in probs.items()}
    return {
        "reading": seg.reading,
        "text": seg.text,
        "idx": seg.idx,                    # 確定した候補の表示上の順位(0 始まり)
        "n_cands": len(seg.cands),
        "cands": seg.cands[:MAX_CANDS],     # 確定したときの表示の順
        "mozc_top": seg.mozc_top,           # 辞書(Mozc)の 1 位
        "base_top": seg.base_top,           # 学習を反映した 1 位(並べ替えの前)
        "ai_top": max(seg.probs, key=seg.probs.get) if seg.probs else None,
        "ai_moved": seg.ai_moved,           # 並べ替えで 1 位が変わった
        "learned": seg.learned,             # 覚えた変換を先頭に出した
        "touched": seg.touched,             # 候補を選び直した
        "picks": seg.picks,                 # 候補を動かした回数(Space・矢印・数字など)
        "probs": probs,
        "user_word": bool(seg.user and seg.text == seg.user[0]),  # 登録した語(userwords.py)を確定した
    }

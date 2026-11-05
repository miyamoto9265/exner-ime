"""変換の記録 (学習データや評価用の変換ミス集めのため)。

確定 1 回ごとに 1 行の JSON を LOCAL\\convlog\\YYYY-MM.jsonl に足す。打った文章と前の文脈もそのまま書く。
確定した直後の記録は手元に置き、確定後の手直し(Backspace、文書の文章の変化)を見てから書き出す。
"""
import datetime
import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import __version__
from .config import LOCAL

log = logging.getLogger(__name__)

CONVLOG_DIR = os.path.join(LOCAL, "convlog")
JST = datetime.timezone(datetime.timedelta(hours=9))
AFTER_KEYS = 60          # 確定後のキーはここまで残す
AFTER_TIMEOUT = 600      # 確定後、これだけ何もなければ文書の文章を待たずに書き出す(秒)
DOC_CHARS = 400          # 次に打ち始めたときの文書の文章(カーソルの前)をここまで残す
SESSION = datetime.datetime.now(JST).strftime("%Y%m%d-%H%M%S")  # 起動ごとの番号


def now_iso():
    return datetime.datetime.now(JST).isoformat(timespec="milliseconds")


_names = {0x08: "BS", 0x09: "TAB", 0x0D: "ENT", 0x1B: "ESC", 0x20: "SP", 0x25: "L", 0x26: "U", 0x27: "R",
          0x28: "D", 0x2E: "DEL", 0x24: "HOME", 0x23: "END", 0x21: "PGUP", 0x22: "PGDN",
          0x75: "F6", 0x76: "F7", 0x78: "F9", 0x19: "HANKAKU", 0xF3: "HANKAKU", 0xF4: "HANKAKU"}


def key_name(vk, mods, ch=None):
    """キーの短い名前。文字キーはその文字、ほかは BS・SP・L(←) など。Shift は S-、Ctrl は C-、Alt は A-。"""
    prefix = ("C-" if mods & 2 else "") + ("A-" if mods & 4 else "") + ("W-" if mods & 8 else "")
    if ch is not None and not prefix:
        return ch
    name = _names.get(vk)
    if name is None:
        name = chr(vk).lower() if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A else f"vk{vk:02X}"
    return prefix + ("S-" if mods & 1 else "") + name


# ---- アプリの名前 (入力方式が送る client は "pid:tid")
_app_cache = {}


def app_of(client):
    try:
        pid = int(str(client).split(":")[0])
    except ValueError:
        return None
    if pid in _app_cache:
        return _app_cache[pid]
    name = None
    if sys.platform == "win32":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(1024)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    name = os.path.basename(buf.value)
                k32.CloseHandle(h)
        except Exception:
            log.exception("could not get app name")
    if len(_app_cache) > 500:
        _app_cache.clear()
    _app_cache[pid] = name
    return name


def window_title():
    """いま前にあるウィンドウの題名(文書名などが分かる)。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        return buf.value
    except Exception:
        return None


class ConvLog:
    """記録の書き出し。書くのは別スレッド 1 本で、順番どおりに足す。"""

    def __init__(self, enabled=lambda: True, directory=CONVLOG_DIR):
        self.enabled, self.dir = enabled, directory
        self.writer = ThreadPoolExecutor(1, thread_name_prefix="convlog")
        self.seq = 0
        self.lock = threading.Lock()

    def next_id(self):
        with self.lock:
            self.seq += 1
            return f"{SESSION}-{self.seq}"

    def write(self, rec):
        if not self.enabled():
            return
        rec.setdefault("ver", __version__)
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        self.writer.submit(self._append, line)

    def _append(self, line):
        try:
            os.makedirs(self.dir, exist_ok=True)
            path = os.path.join(self.dir, datetime.datetime.now(JST).strftime("%Y-%m") + ".jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            log.exception("could not write conversion log")

    def flush(self, timeout=5):
        """書き残しを待つ(テストと終了時)。"""
        self.writer.submit(lambda: None).result(timeout)


class NullLog:
    def next_id(self):
        return ""

    def write(self, rec):
        pass

    def flush(self, timeout=5):
        pass


def round_probs(p):
    return {c: round(v, 5) for c, v in p.items()} if p else None


def stamp():
    return time.monotonic()

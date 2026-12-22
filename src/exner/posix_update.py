"""macOS / Linux の常駐プロセスで、新しい版を確かめて入れ替える流れ(通信は updater.py だけ)。

Windows の app.py の maybe_check_update / install_update と同じ決まり:
  - 設定 update_check がオンなら、1 日 1 回くらい(UPDATE_EVERY)確かめる。
  - 新しい版があれば知らせるだけ。取ってくるのは本人が入力メニューの「更新する」を押したときだけ。
  - 取ってきたファイルは SHA-256 を確かめてから開く(macOS は .dmg を開くと自作のインストーラーが出る。
    Linux は .deb を既定のアプリ(ソフトウェアセンターなど)で開く)。
入力メニュー(Swift の ExnerIMK.swift、Linux の ibus_main.py)はソケットで UPDATE_* を送る(posix_ipc.py)。
"""
import json
import logging
import shutil
import subprocess
import sys
import threading
import time

from . import updater

log = logging.getLogger(__name__)

UPDATE_EVERY = 20 * 3600  # app.py と同じ
KEY = "macos-arm64" if sys.platform == "darwin" else "linux-amd64"


def notify(title, body):
    """画面の隅に知らせを出す(出せなければ黙る)。"""
    try:
        if sys.platform == "darwin":
            script = f"display notification {json.dumps(body)} with title {json.dumps(title)}"
            subprocess.Popen(["osascript", "-e", script], close_fds=True)
        elif shutil.which("notify-send"):
            subprocess.Popen(["notify-send", title, body], close_fds=True)
    except OSError:
        pass


def open_file(path):
    """取ってきたインストーラーを開く。"""
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, path], close_fds=True)


class Updater:
    def __init__(self, settings, check=updater.check, download=updater.download, opener=open_file, notifier=notify):
        self.settings = settings
        self._check, self._download, self._open, self._notify = check, download, opener, notifier
        self.info = None  # 新しい版があれば updater.newer() の形
        self.state = ""  # 入力メニューに出す一言
        self.busy = False
        self.lock = threading.Lock()

    def status(self):
        with self.lock:
            return {"auto": bool(self.settings["update_check"]), "state": self.state, "busy": self.busy,
                    "version": self.info["version"] if self.info else None}

    def set_auto(self, on):
        self.settings["update_check"] = bool(on)

    def tick(self):
        """1 時間ごとなどに呼ぶ。オンで前回から UPDATE_EVERY 経っていれば確かめる。"""
        if self.settings["update_check"] and time.time() - (self.settings["update_checked_at"] or 0) >= UPDATE_EVERY:
            self.check(manual=False)

    def check(self, manual=True, wait=False):
        with self.lock:
            if self.busy:
                return
            self.busy = True
            if manual:
                self.state = "確かめています…"
        self.settings["update_checked_at"] = int(time.time())
        t = threading.Thread(target=self._run_check, args=(manual,), daemon=True, name="update-check")
        t.start()
        if wait:
            t.join()

    def _run_check(self, manual):
        try:
            info = self._check(KEY)
        except OSError:
            with self.lock:
                self.busy = False
                if manual:
                    self.state = "確かめられませんでした（インターネットにつながっていないかもしれません）"
            if manual:
                self._notify("Exner IME", "新しいバージョンを確かめられませんでした（インターネットにつながっていないかもしれません）")
            return
        with self.lock:
            first = info and (not self.info or self.info["version"] != info["version"])
            self.info = info or self.info
            self.state = "" if self.info else "最新のバージョンです"
            self.busy = False
        if first:
            self._notify(f"Exner IME {info['version']} があります", "入力メニューの「更新する」で入れ替えます。")
        elif manual and not info and not self.info:
            self._notify("Exner IME", "最新のバージョンです")

    def install(self, wait=False):
        with self.lock:
            if self.busy or not self.info:
                return
            self.busy = True
            self.state = "ダウンロードしています…"
            info = self.info
        t = threading.Thread(target=self._run_install, args=(info,), daemon=True, name="update-download")
        t.start()
        if wait:
            t.join()

    def _run_install(self, info):
        def progress(done, total):
            with self.lock:
                self.state = f"ダウンロードしています… {done * 100 // total}%" if total else "ダウンロードしています…"
        path = self._download(info, progress)
        ok = False
        if path:
            try:
                self._open(path)
                ok = True
            except OSError:
                pass
        with self.lock:
            self.busy = False
            self.state = "インストーラーを開きました" if ok else "ダウンロードできませんでした。あとでもう一度お試しください。"
        if not ok:
            self._notify("Exner IME", "更新をダウンロードできませんでした。あとでもう一度お試しください。")

    def handle(self, line):
        """posix_ipc から。UPDATE_STATUS / UPDATE_CHECK / UPDATE_INSTALL / UPDATE_AUTO\\t0|1。"""
        if line == "UPDATE_CHECK":
            self.check()
        elif line == "UPDATE_INSTALL":
            self.install()
        elif line.startswith("UPDATE_AUTO\t"):
            self.set_auto(line.endswith("\t1"))
        return json.dumps(self.status(), ensure_ascii=False)

    def run_forever(self):
        """起動から少し待って確かめ、あとは 1 時間ごとに tick()。"""
        time.sleep(60)
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("update tick failed")
            time.sleep(3600)

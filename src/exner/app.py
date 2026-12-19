"""起動と全体のつなぎ。"""
import ctypes
import logging
import os
import queue
import sys
import threading
import tkinter as tk

from . import APP_NAME, exner_lm, local_lm, win32
from .config import Settings, resource_path, setup_logging
from .converter import Converter
from .engine import Engine
from .history import History
from .ui import CandidateWindow, ModeFlash, SettingsWindow

log = logging.getLogger(__name__)
MUTEX_NAME = "ExnerIMESingleInstance"
CMD_TOGGLE, CMD_AI, CMD_SETTINGS, CMD_LIVE, CMD_QUIT = 1, 2, 3, 4, 9


class App:
    def __init__(self):
        self.settings = Settings()
        self.queue = queue.Queue()
        self.server = win32.PipeServer(self.handle)
        self.history = History(enabled=lambda: bool(self.settings["history_enabled"]))
        self.engine = Engine(Converter(), self.settings, lambda what: self.queue.put((what,)), self.server.push,
                             self.history)
        self.root = tk.Tk()
        self.root.withdraw()
        self.settings_window = None
        ctypes.windll.ole32.CoInitialize(None)  # MSAA でキャレット位置を聞くため
        self.candidates = CandidateWindow(self.root, on_settings=self.open_settings)
        self.flash = ModeFlash(self.root)
        self.tray = win32.TrayIcon(
            {"on": resource_path("assets", "app.ico"), "off": resource_path("assets", "app.ico")},  # 日本語/英字は入力の表示(あ/A)が出す
            self.tray_menu, lambda cid: self.queue.put(("cmd", cid)), lambda: self.queue.put(("cmd", CMD_SETTINGS)))

    def handle(self, client, line):
        return self.engine.handle(client, line)

    # ---- 起動
    def run(self):
        self.tray.start()
        self.server.start()
        threading.Thread(target=self.load_models, daemon=True, name="models").start()
        self.update_tray()
        if not self.settings["welcomed"]:
            self.settings["welcomed"] = True
            try:
                win32.install_layout()  # キーボード一覧に入れておく(インストーラでも入れるが、別のユーザー向け)
            except OSError:
                log.exception("could not add keyboard layout")
            self.root.after(300, self.open_settings, True)
        self.root.after(10, self.poll)
        self.root.mainloop()

    def load_models(self):
        """Exner LM があればそれを使う。無い・読めないときだけ、前の方式(GPT-2 で並べ替え)を読み込む。"""
        if not exner_lm.load(self.settings["lm_device"]):
            local_lm.load()

    # ---- UI スレッド
    def poll(self):
        dirty = False
        try:
            while True:
                msg = self.queue.get_nowait()
                if msg[0] == "mode":
                    self.update_tray()
                    self.server.push_all("MODE")  # タスクバーの「あ/A」を合わせてもらう
                    self.flash.show(self.engine.enabled, self.engine.rect)
                elif msg[0] == "cmd":
                    self.command(msg[1])
                dirty = True
        except queue.Empty:
            pass
        if dirty:
            self.candidates.render(self.engine.view())
        self.root.after(10, self.poll)

    def command(self, cid):
        if cid == CMD_TOGGLE:
            self.engine.set_enabled(not self.engine.enabled)
        elif cid == CMD_AI:
            self.set_setting("ai_enabled", not self.engine.ai_enabled)
        elif cid == CMD_LIVE:
            self.set_setting("live_conversion", not self.engine.live_enabled)
        elif cid == CMD_SETTINGS:
            self.open_settings()
        elif cid == CMD_QUIT:
            self.quit()

    def tray_menu(self):
        return [(CMD_TOGGLE, "日本語入力（半角/全角）", self.engine.enabled),
                (CMD_AI, "AI で変換", self.engine.ai_enabled),
                (CMD_LIVE, "ライブ変換（試作）", self.engine.live_enabled),
                None,
                (CMD_SETTINGS, "設定…", False),
                None,
                (CMD_QUIT, f"{APP_NAME} を終了", False)]

    def update_tray(self):
        on = self.engine.enabled
        self.tray.update("on" if on else "off", f"{APP_NAME} — {'日本語' if on else '英字'}")

    def set_setting(self, key, value):
        self.settings[key] = value
        self.update_tray()

    def open_settings(self, welcome=False):
        if self.settings_window and self.settings_window.win.winfo_exists():
            self.settings_window.win.lift()
            self.settings_window.win.focus_force()
            return
        self.settings_window = SettingsWindow(self.root, self, welcome)

    def quit(self):
        self.engine.set_enabled(False)
        self.tray.remove()
        self.root.destroy()
        os._exit(0)


def main():
    setup_logging()
    args = sys.argv[1:]
    if "--setup" in args:  # インストール時(本人として): キーボード一覧に入れ、ログイン時に起動する
        win32.install_layout()
        win32.set_autostart(APP_NAME, True)
        return
    if "--unsetup" in args:  # アンインストール時(本人として)
        win32.install_layout(remove=True)
        win32.set_autostart(APP_NAME, False)
        return
    if not win32.single_instance(MUTEX_NAME):
        return  # 入力方式から何度か起動されることがあるので、黙って終わる
    try:
        App().run()
    except Exception:
        log.exception("fatal error")
        win32.message_box(f"{APP_NAME} を続けられなくなりました。\n記録: %LOCALAPPDATA%\\{APP_NAME}\\exner.log",
                          APP_NAME, 0x10)
        raise

"""起動と全体のつなぎ。"""
import ctypes
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk

from . import APP_NAME, ai, win32
from .config import Settings, resource_path, setup_logging
from .converter import Converter
from .engine import Engine
from .ui import CandidateWindow, ModeFlash, SettingsWindow

log = logging.getLogger(__name__)
MUTEX_NAME = "SakiyomiSingleInstance"
CMD_TOGGLE, CMD_AI, CMD_SETTINGS, CMD_QUIT = 1, 2, 3, 9


class App:
    def __init__(self):
        self.settings = Settings()
        self.queue = queue.Queue()
        self.engine = Engine(Converter(), self.settings, lambda what: self.queue.put((what,)))
        self.root = tk.Tk()
        self.root.withdraw()
        self.settings_window = None
        ctypes.windll.ole32.CoInitialize(None)  # MSAA でキャレット位置を聞くため
        self.candidates = CandidateWindow(self.root)
        self.flash = ModeFlash(self.root)
        self.tray = win32.TrayIcon(
            {"on": resource_path("assets", "tray_on.ico"), "off": resource_path("assets", "tray_off.ico")},
            self.tray_menu, lambda cid: self.queue.put(("cmd", cid)), lambda: self.queue.put(("cmd", CMD_TOGGLE)))

    # ---- 起動
    def run(self):
        self.tray.start()
        win32.KeyboardHook(self.engine.on_key, lambda: not self.engine.composing()).start()
        threading.Thread(target=self.engine.guard_windows_ime, daemon=True, name="ime-guard").start()
        threading.Thread(target=self.keep_warm, daemon=True, name="keep-warm").start()
        self.engine.set_enabled(bool(self.settings["start_on"]))
        self.update_tray()
        if not self.settings["welcomed"]:
            self.settings["welcomed"] = True
            self.root.after(300, self.open_settings, True)
        self.root.after(10, self.poll)
        self.root.mainloop()

    def keep_warm(self):
        """AI への接続が切れないよう、ときどき軽い通信をする。"""
        while True:
            if self.engine.enabled and self.engine.ai_enabled:
                ai.keep_warm()
            time.sleep(30)

    # ---- UI スレッド
    def poll(self):
        dirty = False
        try:
            while True:
                msg = self.queue.get_nowait()
                if msg[0] == "mode":
                    self.update_tray()
                    self.flash.show(self.engine.enabled)
                elif msg[0] == "cmd":
                    self.command(msg[1])
                dirty = True
        except queue.Empty:
            pass
        if dirty:
            self.candidates.render(self.engine.view(), self.engine.composing)
        self.root.after(10, self.poll)

    def command(self, cid):
        if cid == CMD_TOGGLE:
            self.engine.set_enabled(not self.engine.enabled)
        elif cid == CMD_AI:
            self.set_setting("ai_enabled", not self.engine.ai_enabled)
        elif cid == CMD_SETTINGS:
            self.open_settings()
        elif cid == CMD_QUIT:
            self.quit()

    def tray_menu(self):
        return [(CMD_TOGGLE, "日本語入力", self.engine.enabled),
                (CMD_AI, "AI で並べ替え", self.engine.ai_enabled),
                None,
                (CMD_SETTINGS, "設定…", False),
                None,
                (CMD_QUIT, f"{APP_NAME} を終了", False)]

    def update_tray(self):
        on = self.engine.enabled
        self.tray.update("on" if on else "off", f"{APP_NAME} — 日本語入力 {'オン' if on else 'オフ'}")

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
    if "--remove-key" in sys.argv:  # アンインストール時に保存した API キーを消す
        ai.set_key("")
        return
    if not win32.single_instance(MUTEX_NAME):
        win32.message_box(f"{APP_NAME} はすでに起動しています。\n画面右下の通知領域のアイコンから操作できます。", APP_NAME)
        return
    try:
        App().run()
    except Exception:
        log.exception("fatal error")
        win32.message_box(f"{APP_NAME} を続けられなくなりました。\n記録: %LOCALAPPDATA%\\{APP_NAME}\\sakiyomi.log",
                          APP_NAME, 0x10)
        raise

"""起動と全体のつなぎ。"""
import ctypes
import logging
import os
import queue
import sys
import subprocess
import threading
import time
import tkinter as tk

from . import APP_NAME, exner_lm, feedback, local_lm, updater, win32
from .config import Settings, candidate_zoom, resource_path, setup_logging
from .converter import Converter
from .engine import Engine
from .ui import CandidateWindow, ModeFlash, SettingsWindow, WordFlash

log = logging.getLogger(__name__)
MUTEX_NAME = "ExnerIMESingleInstance"
CMD_TOGGLE, CMD_AI, CMD_SETTINGS, CMD_UPDATE, CMD_LIVE, CMD_FEEDBACK, CMD_DICT, CMD_KANA, CMD_QUIT, CMD_SECRET = (
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10
)
UPDATE_EVERY = 20 * 3600  # 新しい版を確かめる間隔(秒)。起動のたびではなく 1 日 1 回くらい
POLL_MS = 1000  # 念のための見回りの間隔。ふだんは WakeQueue が知らせた時だけ動く


class WakeQueue(queue.Queue):
    """入れたら wake を立てる Queue。UI スレッドを 10ms ごとに起こして見に行く代わりに、
    入ったときだけ起こす(何も打っていないときの CPU を減らすため)。"""

    def __init__(self):
        super().__init__()
        self.wake = threading.Event()

    def put(self, item, block=True, timeout=None):
        super().put(item, block, timeout)
        self.wake.set()


class App:
    def __init__(self):
        self.settings = Settings()
        self.queue = WakeQueue()
        self.server = win32.PipeServer(self.handle)
        self.engine = Engine(Converter(), self.settings, lambda what: self.queue.put((what,)), self.server.push,
                             on_word=lambda reading, word: self.queue.put(("word", reading, word)))
        self.root = tk.Tk()
        self.root.withdraw()
        self.settings_window = None
        self.update_info, self.update_state = None, ""  # 新しい版、更新の進み具合(設定の画面に出す)
        ctypes.windll.ole32.CoInitialize(None)  # MSAA でキャレット位置を聞くため
        self.candidates = CandidateWindow(
            self.root,
            on_settings=self.open_settings,
            size=lambda: candidate_zoom(self.settings["candidate_size"]),
            on_pick=self.pick_candidate,
            on_seg=self.pick_segment,
            on_page=self.turn_page,
        )
        self.flash = ModeFlash(self.root)
        self.word_flash = WordFlash(self.root)  # 自動ユーザー辞書登録で語を覚えたときの知らせ
        self.tray = win32.TrayIcon(
            {"on": resource_path("assets", "app.ico"), "off": resource_path("assets", "app.ico")},  # 日本語/英字は入力の表示(あ/A)が出す
            self.tray_menu, lambda cid: self.queue.put(("cmd", cid)), lambda: self.queue.put(("cmd", CMD_SETTINGS)))

    def handle(self, client, line):
        return self.engine.handle(client, line)

    def pick_candidate(self, page_idx):
        self.engine.handle(self.engine.client or "ui", f"CLICK_CAND\t{page_idx}")
        self.candidates.render(self.engine.view())

    def pick_segment(self, seg_idx):
        self.engine.handle(self.engine.client or "ui", f"CLICK_SEG\t{seg_idx}")
        self.candidates.render(self.engine.view())

    def turn_page(self, delta):
        self.engine.handle(self.engine.client or "ui", f"PAGE\t{delta}")
        self.candidates.render(self.engine.view())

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
        self.root.bind("<<ExnerWake>>", lambda e: self.drain())
        threading.Thread(target=self.waker, daemon=True, name="ui-waker").start()
        self.root.after(10, self.poll)
        self.root.after(60_000, self.maybe_check_update)
        self.root.mainloop()

    def load_models(self):
        """Exner LM があればそれを使う。無い・読めないときだけ、前の方式(GPT-2 で並べ替え)を読み込む。"""
        if not exner_lm.load(self.settings["lm_device"], self.settings["lm_release_minutes"]):
            local_lm.load()

    # ---- UI スレッド
    def waker(self):
        """キューに入ったら UI スレッドに <<ExnerWake>> を送る。tkinter はほかのスレッドからの呼び出しを
        UI スレッドに渡して終わるまで待つので、ロックを持たないこの専用のスレッドから呼ぶ(engine のロックを
        持ったまま呼ぶと、UI スレッドがそのロックを待っていたときに止まる)。"""
        while True:
            self.queue.wake.wait()
            self.queue.wake.clear()
            try:
                self.root.event_generate("<<ExnerWake>>", when="tail")
            except RuntimeError:  # mainloop がまだ始まっていない
                self.queue.wake.set()
                time.sleep(0.02)
            except tk.TclError:  # 終了した
                return

    def poll(self):
        self.drain()
        self.root.after(POLL_MS, self.poll)

    def drain(self):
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
                elif msg[0] == "update":
                    self.on_update_found(msg[1])
                elif msg[0] == "update_state":
                    self.update_state = msg[1]
                    self.refresh_settings()
                elif msg[0] == "dict":
                    self.refresh_settings()
                elif msg[0] == "open_settings":
                    self.open_settings()
                elif msg[0] == "open_dict":
                    prefill, self.engine.dict_prefill = self.engine.dict_prefill, ""
                    self.open_settings(page="dict", prefill=prefill)
                elif msg[0] == "tray_menu":
                    pos, self.engine.tray_menu_pos = self.engine.tray_menu_pos, None
                    self.tray.show_menu(*(pos or ()))
                elif msg[0] == "word":
                    try:
                        self.word_flash.show(msg[2], msg[1], self.engine.rect)
                    except Exception:  # 知らせが出せなくても入力は続ける
                        log.exception("could not show the registered word")
                dirty = True
        except queue.Empty:
            pass
        if dirty:
            self.candidates.render(self.engine.view())

    def command(self, cid):
        if cid == CMD_TOGGLE:
            self.engine.set_enabled(not self.engine.enabled)
        elif cid == CMD_AI:
            self.set_setting("ai_enabled", not self.engine.ai_enabled)
        elif cid == CMD_LIVE:
            self.set_setting("live_conversion", not self.engine.live_enabled)
        elif cid == CMD_KANA:
            self.set_kana_input(not self.engine.kana_mode)
        elif cid == CMD_SECRET:
            self.set_setting("secret_mode", not self.engine.secret_mode)
            self.refresh_settings()
        elif cid == CMD_SETTINGS:
            self.open_settings()
        elif cid == CMD_DICT:
            self.open_settings(page="dict")
        elif cid == CMD_UPDATE:
            self.install_update()
        elif cid == CMD_FEEDBACK:
            feedback.open_feedback()
        elif cid == CMD_QUIT:
            self.quit()

    def tray_menu(self):
        return [(CMD_TOGGLE, "日本語入力（半角/全角）", self.engine.enabled),
                (CMD_AI, "AI で変換", self.engine.ai_enabled),
                (CMD_LIVE, "ライブ変換", self.engine.live_enabled),
                (CMD_KANA, "かな入力", self.engine.kana_mode),
                (CMD_SECRET, "シークレットモード（学習停止）", self.engine.secret_mode),
                None,
                (CMD_SETTINGS, "設定…", False),
                (CMD_DICT, "ユーザー辞書（単語登録）…", False),
                (CMD_FEEDBACK, "ご意見・不具合の報告…", False),
                *([(CMD_UPDATE, f"{APP_NAME} {self.update_info['version']} に更新", False)] if self.update_info else []),
                None,
                (CMD_QUIT, f"{APP_NAME} を終了", False)]

    def update_tray(self):
        on = self.engine.enabled
        sec = "（シークレット）" if self.engine.secret_mode else ""
        self.tray.update("on" if on else "off", f"{APP_NAME} — {'日本語' if on else '英字'}{sec}")

    def set_setting(self, key, value):
        self.settings[key] = value
        with self.engine.lock:
            if not self.engine.composing():
                self.engine.reset()
        self.update_tray()

    def set_kana_input(self, on):
        """かな入力とローマ字入力を切り替える。入力中の文字は先に確定する(打ちかけのローマ字を残さない)。"""
        with self.engine.lock:
            if self.engine.composing():
                self.engine.commit()
                if self.engine.client:
                    self.engine.push(self.engine.client)
        self.set_setting("kana_input", on)

    def open_settings(self, welcome=False, page="general", prefill=""):
        if self.settings_window and self.settings_window.win.winfo_exists():
            if prefill:
                self.settings_window.prefill_word = prefill
            if (page != "general" and self.settings_window.page != page) or prefill:
                self.settings_window.go(page)
            self.settings_window.win.lift()
            self.settings_window.win.focus_force()
            return
        self.settings_window = SettingsWindow(self.root, self, welcome, page, prefill=prefill)

    # ---- 更新(通信は updater.py だけ)
    def maybe_check_update(self, force=False):
        self.root.after(3600_000, self.maybe_check_update)
        if not force and (not self.settings["update_check"]
                          or time.time() - (self.settings["update_checked_at"] or 0) < UPDATE_EVERY):
            return
        self.settings["update_checked_at"] = int(time.time())
        if force:
            self.queue.put(("update_state", "確かめています…"))

        def run():
            try:
                self.queue.put(("update", updater.check()))
            except OSError:
                self.queue.put(("update_state", "確かめられませんでした（インターネットにつながっていないかもしれません）"))
        threading.Thread(target=run, daemon=True, name="update-check").start()

    def on_update_found(self, info):
        first = info and (not self.update_info or self.update_info["version"] != info["version"])
        self.update_info = info or self.update_info
        self.update_state = "" if self.update_info else "最新のバージョンです"
        if first:
            self.tray.balloon(f"{APP_NAME} {info['version']} があります", "ここを押すと更新します。",
                              lambda: self.queue.put(("cmd", CMD_UPDATE)))
        self.refresh_settings()

    def install_update(self):
        """新しい版のインストーラーを取ってきて、そのままインストールを始める(UAC は出る)。"""
        info = self.update_info
        if not info or self.update_state.startswith("ダウンロード"):
            return

        def run():
            def progress(done, total):
                pct = f" {done * 100 // total}%" if total else ""
                self.queue.put(("update_state", f"ダウンロードしています…{pct}"))
            path = updater.download(info, progress)
            if not path:
                self.queue.put(("update_state", "ダウンロードできませんでした。あとでもう一度お試しください。"))
                return
            self.queue.put(("update_state", "インストーラーを起動しました"))
            subprocess.Popen([path, "/update"], close_fds=True)  # 押さなくてもインストールを始める
        self.update_state = "ダウンロードしています…"
        self.refresh_settings()
        threading.Thread(target=run, daemon=True, name="update-download").start()

    def refresh_settings(self):
        if self.settings_window and self.settings_window.win.winfo_exists():
            self.settings_window.draw()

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
        win32.forget_tip_user_settings()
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

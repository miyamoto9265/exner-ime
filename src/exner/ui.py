"""画面: 候補ウィンドウ、オン/オフの表示、設定画面。"""
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from . import APP_NAME, __version__, ai, win32
from .config import resource_path

FONT = "Yu Gothic UI"
INK, SUBTLE, LINE, ACCENT, SELECT_BG = "#1f1f1f", "#8a8a8a", "#d4d4d4", "#2f6fdd", "#e6eefc"


class CandidateWindow:
    """変換候補。入力中の文字の行のすぐ下(入りきらなければ上)に出す。"""

    def __init__(self, root):
        self.root = root
        self.win = tk.Toplevel(root, bg=LINE)
        self.hwnd = win32.make_floating(self.win)
        body = tk.Frame(self.win, bg="#ffffff")
        body.pack(padx=1, pady=1)
        self.segs = tk.Frame(body, bg="#ffffff")
        self.seg_labels = []
        self.rows = []
        self.list = tk.Frame(body, bg="#ffffff")
        self.list.pack(fill="x", pady=(4, 2))
        for _ in range(9):
            row = tk.Frame(self.list, bg="#ffffff")
            bar = tk.Frame(row, width=3, bg="#ffffff")
            bar.pack(side="left", fill="y")
            num = tk.Label(row, font=(FONT, 9), fg=SUBTLE, bg="#ffffff", width=2, anchor="e")
            num.pack(side="left", padx=(6, 6))
            text = tk.Label(row, font=(FONT, 12), fg=INK, bg="#ffffff", anchor="w")
            text.pack(side="left", padx=(0, 4), pady=1)
            mark = tk.Label(row, text="•", font=(FONT, 9), fg=ACCENT, bg="#ffffff")
            self.rows.append((row, bar, num, text, mark))
        self.footer = tk.Frame(body, bg="#ffffff")
        self.note = tk.Label(self.footer, font=(FONT, 8), fg=SUBTLE, bg="#ffffff", anchor="w")
        self.note.pack(side="left", padx=(9, 6))
        self.page = tk.Label(self.footer, font=(FONT, 8), fg=SUBTLE, bg="#ffffff", anchor="e")
        self.page.pack(side="right", padx=(6, 8))
        self.footer.pack(fill="x", pady=(0, 4))
        self.visible, self.anchor = False, None

    def capture_anchor(self, composing):
        if self.anchor is None and composing():
            x, top, h = win32.caret_rect()
            self.anchor = (x - h // 2, top, h)  # アプリに1文字目が入った直後なので、そのぶん左へ戻す

    def render(self, view, composing):
        if view is None:
            self.anchor = None
        if view is None or view.get("typing"):
            if self.visible:
                win32.hide(self.hwnd)
            self.visible = False
            if view and self.anchor is None:
                self.root.after(30, self.capture_anchor, composing)
            return
        if self.anchor is None:
            self.capture_anchor(composing)
            if self.anchor is None:
                return
        x, top, h = self.anchor

        # 文節が複数あるときだけ、どの文節を選んでいるかを小さく出す(アプリ内では下線を引けないため)
        if view["segs"]:
            while len(self.seg_labels) < len(view["segs"]):
                self.seg_labels.append(tk.Label(self.segs, font=(FONT, 9), padx=3, pady=1, bd=0))
            for i, lab in enumerate(self.seg_labels):
                if i < len(view["segs"]):
                    text, focus = view["segs"][i]
                    lab.config(text=text, bg=SELECT_BG if focus else "#ffffff", fg=INK if focus else SUBTLE)
                    lab.pack(side="left")
                else:
                    lab.pack_forget()
            self.segs.pack(fill="x", padx=6, pady=(5, 0), before=self.list)
        else:
            self.segs.pack_forget()

        for i, (row, bar, num, text, mark) in enumerate(self.rows):
            if i < len(view["cands"]):
                n, cand, selected, ai_pick = view["cands"][i]
                bg = SELECT_BG if selected else "#ffffff"
                for w in (row, num, text, mark):
                    w.config(bg=bg)
                bar.config(bg=ACCENT if selected else bg)
                num.config(text=str(n), fg=ACCENT if selected else SUBTLE)
                text.config(text=cand)
                if ai_pick:
                    mark.pack(side="left", padx=(0, 10))
                else:
                    mark.pack_forget()
                row.pack(fill="x")
            else:
                row.pack_forget()
        self.note.config(text=view["note"])
        self.page.config(text=view.get("page", ""))

        self.win.update_idletasks()
        w, wh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        w = max(w, 150)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        px, py = min(max(0, x), sw - w), top + h + 8
        if py + wh > sh - 8:
            py = top - wh - 6
        self.win.geometry(f"{w}x{wh}+{px}+{py}")
        win32.place(self.hwnd, px, py, w, wh)
        self.visible = True


class ModeFlash:
    """オン/オフを切り替えたとき、入力位置のそばに「あ」「A」を一瞬だけ出す。"""

    def __init__(self, root):
        self.root = root
        self.win = tk.Toplevel(root, bg="#2b2b2b")
        self.hwnd = win32.make_floating(self.win)
        self.label = tk.Label(self.win, font=(FONT, 16, "bold"), fg="#ffffff", bg="#2b2b2b", width=2, pady=2)
        self.label.pack(padx=6, pady=4)
        self.timer = None

    def show(self, enabled):
        self.label.config(text="あ" if enabled else "A")
        self.win.update_idletasks()
        x, top, h = win32.caret_rect()
        w, wh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        self.win.geometry(f"{w}x{wh}+{x}+{top + h + 8}")
        win32.place(self.hwnd, x, top + h + 8, w, wh)
        if self.timer:
            self.root.after_cancel(self.timer)
        self.timer = self.root.after(700, lambda: win32.hide(self.hwnd))


class SettingsWindow:
    def __init__(self, root, app, welcome=False):
        self.app = app
        self.win = tk.Toplevel(root)
        self.win.title(f"{APP_NAME} の設定")
        self.win.resizable(False, False)
        try:
            self.win.iconbitmap(resource_path("assets", "app.ico"))
        except tk.TclError:
            pass
        style = ttk.Style(self.win)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Head.TLabel", font=(FONT, 11, "bold"))
        style.configure("Body.TLabel", font=(FONT, 9))
        style.configure("Note.TLabel", font=(FONT, 9), foreground="#666666")
        style.configure("TCheckbutton", font=(FONT, 9))
        style.configure("TButton", font=(FONT, 9))

        f = ttk.Frame(self.win, padding=(22, 18, 22, 14))
        f.pack(fill="both", expand=True)
        wrap = int(self.win.winfo_fpixels("4.8i"))  # 画面の拡大率に合わせた折り返し幅

        if welcome:
            ttk.Label(f, text=f"{APP_NAME} へようこそ", font=(FONT, 14, "bold")).pack(anchor="w")
            ttk.Label(f, style="Body.TLabel", wraplength=wrap, justify="left",
                      text="半角/全角キーかCtrl+Shift+Spaceで、日本語入力のオン・オフを切り替えます。"
                           "通知領域のアイコンからも操作できます。").pack(anchor="w", pady=(4, 14))

        ttk.Label(f, text="AI による並べ替え", style="Head.TLabel").pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="文脈から、ふさわしい変換を先頭に出します。使うにはOpenAIのAPIキーが必要です。"
                       "なくても通常の変換は使えます。").pack(anchor="w", pady=(2, 6))
        self.ai_var = tk.BooleanVar(value=app.settings["ai_enabled"])
        ttk.Checkbutton(f, text="AI で並べ替える", variable=self.ai_var, command=self.save_ai).pack(anchor="w")

        keyrow = ttk.Frame(f)
        keyrow.pack(fill="x", pady=(8, 0))
        ttk.Label(keyrow, text="API キー", style="Body.TLabel").pack(side="left")
        self.key_var = tk.StringVar()
        self.key_entry = ttk.Entry(keyrow, textvariable=self.key_var, show="•", width=34)
        self.key_entry.pack(side="left", padx=(8, 6))
        ttk.Button(keyrow, text="保存", command=self.save_key, width=6).pack(side="left")
        ttk.Button(keyrow, text="削除", command=self.delete_key, width=6).pack(side="left", padx=(4, 0))
        self.key_status = ttk.Label(f, style="Note.TLabel")
        self.key_status.pack(anchor="w", pady=(4, 0))
        self.refresh_key_status()

        ttk.Separator(f).pack(fill="x", pady=14)
        ttk.Label(f, text="操作", style="Head.TLabel").pack(anchor="w")
        self.hankaku_var = tk.BooleanVar(value=app.settings["hankaku_toggle"])
        ttk.Checkbutton(f, text="半角/全角キーで切り替える（Ctrl+Shift+Spaceはいつでも使えます）",
                        variable=self.hankaku_var,
                        command=lambda: app.set_setting("hankaku_toggle", self.hankaku_var.get())).pack(anchor="w", pady=(4, 0))
        self.start_var = tk.BooleanVar(value=app.settings["start_on"])
        ttk.Checkbutton(f, text="起動したら日本語入力をオンにする", variable=self.start_var,
                        command=lambda: app.set_setting("start_on", self.start_var.get())).pack(anchor="w", pady=(2, 0))
        self.auto_var = tk.BooleanVar(value=win32.autostart_enabled(APP_NAME))
        ttk.Checkbutton(f, text="Windows の起動時に開始する", variable=self.auto_var,
                        command=lambda: win32.set_autostart(APP_NAME, self.auto_var.get())).pack(anchor="w", pady=(2, 0))

        ttk.Separator(f).pack(fill="x", pady=14)
        ttk.Label(f, text="学習とプライバシー", style="Head.TLabel").pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="かな漢字変換はこのPCの中だけで行います。AIで並べ替えるときは、変換中の文と"
                       "直前に入力した文（最大200文字）をOpenAIに送ります。入力した文章を記録することはありません。"
                       "選び直した変換は、このPCに覚えておきます。").pack(anchor="w", pady=(2, 8))
        ttk.Button(f, text="覚えた変換を消去", command=self.clear_learned).pack(anchor="w")

        bottom = ttk.Frame(f)
        bottom.pack(fill="x", pady=(18, 0))
        ttk.Label(bottom, text=f"{APP_NAME} {__version__}", style="Note.TLabel").pack(side="left")
        ttk.Button(bottom, text="閉じる", command=self.win.destroy).pack(side="right")

        self.win.update_idletasks()
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        self.win.geometry(f"+{(sw - w) // 2}+{(sh - h) // 3}")
        self.win.lift()
        self.win.focus_force()
        if welcome:
            self.key_entry.focus_set()

    def refresh_key_status(self, text=None):
        if text is None:
            saved = ai.saved_key()
            if saved:
                text = f"保存済み（…{saved[-4:]}）"
            elif ai.get_key():
                text = "環境変数 OPENAI_API_KEY のキーを使っています"
            else:
                text = "未設定"
        self.key_status.config(text=text)

    def save_ai(self):
        self.app.set_setting("ai_enabled", self.ai_var.get())

    def save_key(self):
        key = self.key_var.get().strip()
        if not key:
            return
        self.refresh_key_status("確認しています…")

        def check():
            problem = ai.check_key(key)
            if problem is None:
                ai.set_key(key)
            self.win.after(0, self._after_check, problem)

        threading.Thread(target=check, daemon=True).start()

    def _after_check(self, problem):
        if problem:
            self.refresh_key_status(problem)
            return
        self.key_var.set("")
        self.refresh_key_status("保存しました")
        self.win.after(1500, self.refresh_key_status)

    def delete_key(self):
        ai.set_key("")
        self.refresh_key_status()

    def clear_learned(self):
        if messagebox.askyesno(APP_NAME, "覚えた変換をすべて消去しますか？", parent=self.win):
            self.app.engine.clear_learned()

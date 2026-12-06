"""画面: 候補ウィンドウ、オン/オフの表示、設定画面。"""
import os
import tkinter as tk
from tkinter import messagebox, ttk

from . import APP_NAME, __version__, werni, win32
from .config import resource_path
from .history import HISTORY_DIR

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
            note = tk.Label(row, font=(FONT, 8), fg=SUBTLE, bg="#ffffff", anchor="e")  # 記号の説明など
            self.rows.append((row, bar, num, text, mark, note))
        self.footer = tk.Frame(body, bg="#ffffff")
        self.note = tk.Label(self.footer, font=(FONT, 8), fg=SUBTLE, bg="#ffffff", anchor="w")
        self.note.pack(side="left", padx=(9, 6))
        self.page = tk.Label(self.footer, font=(FONT, 8), fg=SUBTLE, bg="#ffffff", anchor="e")
        self.page.pack(side="right", padx=(6, 8))
        self.footer.pack(fill="x", pady=(0, 4))
        self.visible, self.anchor = False, None

    def render(self, view):
        """view が None なら隠す。位置は入力方式が知らせてきた入力中の文字の位置(なければキャレット)。"""
        if view is None:
            if self.visible:
                win32.hide(self.hwnd)
            self.visible = False
            return
        if view["rect"]:
            left, top, right, bottom = view["rect"]
            x, h = left, bottom - top
        else:
            x, top, h = win32.caret_rect()

        # 文節が複数あるときだけ、どの文節を選んでいるかを小さく出す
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

        for i, (row, bar, num, text, mark, note) in enumerate(self.rows):
            if i < len(view["cands"]):
                n, cand, selected, ai_pick, desc = view["cands"][i]
                bg = SELECT_BG if selected else "#ffffff"
                for w in (row, num, text, mark, note):
                    w.config(bg=bg)
                if desc:
                    note.config(text=desc)
                    note.pack(side="right", padx=(12, 8))
                else:
                    note.pack_forget()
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
        px, py = min(max(0, x), sw - w), top + h + 4
        if py + wh > sh - 8:
            py = max(0, top - wh - 4)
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

    def show(self, enabled, rect=None):
        self.label.config(text="あ" if enabled else "A")
        self.win.update_idletasks()
        if rect:
            x, top, h = rect[0], rect[1], rect[3] - rect[1]
        else:
            x, top, h = win32.caret_rect()
        w, wh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        self.win.geometry(f"{w}x{wh}+{x}+{top + h + 8}")
        win32.place(self.hwnd, x, top + h + 8, w, wh)
        if self.timer:
            self.root.after_cancel(self.timer)
        self.timer = self.root.after(700, lambda: win32.hide(self.hwnd))


def engine_status():
    """いま使っている変換モデルの説明(設定画面に出す)。"""
    model = werni.get()
    if model:
        where = {"DmlExecutionProvider": "GPU", "CUDAExecutionProvider": "GPU"}.get(model.provider, "CPU")
        return f"モデル: Werni {model.name}（{where} で動作）"
    if werni.loading():
        return "モデル: 読み込み中"
    return "モデル: Werni が見つからないので、前の方式（GPT-2 で並べ替え）で動いています"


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
                      text="Win+Spaceか、タスクバーの入力方式の一覧から「Exner IME」を選ぶと使えます。"
                           "日本語と英字は半角/全角キーで切り替えます。").pack(anchor="w", pady=(4, 14))

        ttk.Label(f, text="AI による変換", style="Head.TLabel").pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="同じ読みの言葉（会う・合う など）を、前後の文脈から判断して、ふさわしいものを先頭に出します。"
                       "判断はこのPCの中のモデルで行います。").pack(anchor="w", pady=(2, 6))
        self.ai_var = tk.BooleanVar(value=app.settings["ai_enabled"])
        ttk.Checkbutton(f, text="AI で変換する", variable=self.ai_var, command=self.save_ai).pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text=engine_status()).pack(anchor="w", pady=(6, 0))
        self.live_var = tk.BooleanVar(value=app.settings["live_conversion"])
        ttk.Checkbutton(f, text="ライブ変換（試作）", variable=self.live_var,
                        command=lambda: app.set_setting("live_conversion", self.live_var.get())).pack(anchor="w", pady=(8, 0))
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="Space を押さなくても、打つそばから漢字かな交じりに変わります。Enter で見えているとおりに確定、"
                       "Space で今までどおり候補を出して選び直せます。かなのまま確定するときは F6、カタカナは F7。").pack(anchor="w", pady=(2, 0))

        ttk.Separator(f).pack(fill="x", pady=14)
        ttk.Label(f, text="起動", style="Head.TLabel").pack(anchor="w")
        self.start_var = tk.BooleanVar(value=app.settings["start_on"])
        ttk.Checkbutton(f, text="日本語入力から始める（オフなら英字から）", variable=self.start_var,
                        command=lambda: app.set_setting("start_on", self.start_var.get())).pack(anchor="w", pady=(4, 0))
        self.auto_var = tk.BooleanVar(value=win32.autostart_enabled(APP_NAME))
        ttk.Checkbutton(f, text="Windows の起動時に開始する", variable=self.auto_var,
                        command=lambda: win32.set_autostart(APP_NAME, self.auto_var.get())).pack(anchor="w", pady=(2, 0))

        ttk.Separator(f).pack(fill="x", pady=14)
        ttk.Label(f, text="学習とプライバシー", style="Head.TLabel").pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="かな漢字変換と AI による並べ替えは、このPCの中だけで行います。入力した文章を外部に送ることは"
                       "ありません。選び直した変換は、このPCに覚えておきます。").pack(anchor="w", pady=(2, 8))
        ttk.Button(f, text="覚えた変換を消去", command=self.clear_learned).pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="変換の記録（開発用）: 打ったキー・読み・候補と選んだ順位・前の文脈・アプリ名・ウィンドウ名・"
                       "確定後の手直しを、このPCの history フォルダに残します。外部には送りません。").pack(anchor="w", pady=(10, 4))
        self.history_var = tk.BooleanVar(value=app.settings["history_enabled"])
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Checkbutton(row, text="変換を記録する", variable=self.history_var,
                        command=lambda: app.set_setting("history_enabled", self.history_var.get())).pack(side="left")
        ttk.Button(row, text="記録の場所を開く", command=self.open_history).pack(side="left", padx=(12, 0))

        ttk.Separator(f).pack(fill="x", pady=14)
        ttk.Label(f, text="自動ユーザー辞書登録", style="Head.TLabel").pack(anchor="w")
        ttk.Label(f, style="Note.TLabel", wraplength=wrap, justify="left",
                  text="辞書にない語を、別の語を確定して後ろを消す操作で 1 文字ずつ組み立てると、最初に打った読みと組にして"
                       "登録します（例: たいし → 胎児の「胎」と脂肪の「脂」で 胎脂）。登録した語も AI が文脈で採点して並べます"
                       "（胎脂が残る → 胎脂、それに対して → 対して）。AI を使わないときは、1 回目は候補の 2 番目、2 回目からは先頭に出します。").pack(anchor="w", pady=(2, 6))
        self.user_auto_var = tk.BooleanVar(value=app.settings["user_words_auto"])
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Checkbutton(row, text="自動ユーザー辞書登録を使う", variable=self.user_auto_var,
                        command=lambda: app.set_setting("user_words_auto", self.user_auto_var.get())).pack(side="left")
        ttk.Button(row, text="ユーザー辞書…", command=lambda: UserWordsWindow(self.win, app)).pack(side="left", padx=(12, 0))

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

    def save_ai(self):
        self.app.set_setting("ai_enabled", self.ai_var.get())

    def open_history(self):
        os.makedirs(HISTORY_DIR, exist_ok=True)
        os.startfile(HISTORY_DIR)

    def clear_learned(self):
        if messagebox.askyesno(APP_NAME, "覚えた変換をすべて消去しますか？", parent=self.win):
            self.app.engine.clear_learned()


class UserWordsWindow:
    """登録した語の一覧。消す・手で足す。"""

    def __init__(self, parent, app):
        self.words = app.engine.user_words
        self.win = tk.Toplevel(parent)
        self.win.title(f"{APP_NAME} のユーザー辞書")
        try:
            self.win.iconbitmap(resource_path("assets", "app.ico"))
        except tk.TclError:
            pass
        f = ttk.Frame(self.win, padding=(16, 14, 16, 12))
        f.pack(fill="both", expand=True)
        ttk.Label(f, style="Note.TLabel", justify="left",
                  text="回数が 2 以上の語は候補の先頭、1 の語は 2 番目に出ます。").pack(anchor="w", pady=(0, 6))
        cols = ("reading", "word", "n", "added", "how")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=12, selectmode="extended")
        for c, title, w in zip(cols, ("読み", "語", "回数", "登録日", "登録のしかた"), (130, 130, 50, 90, 90)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=w, anchor="e" if c == "n" else "w")
        self.tree.pack(fill="both", expand=True)
        row = ttk.Frame(f)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="選んだ語を消す", command=self.remove).pack(side="left")
        add = ttk.Frame(f)
        add.pack(fill="x", pady=(12, 0))
        ttk.Label(add, text="読み", style="Body.TLabel").pack(side="left")
        self.reading = ttk.Entry(add, width=14)
        self.reading.pack(side="left", padx=(4, 10))
        ttk.Label(add, text="語", style="Body.TLabel").pack(side="left")
        self.word = ttk.Entry(add, width=14)
        self.word.pack(side="left", padx=(4, 10))
        ttk.Button(add, text="追加", command=self.add).pack(side="left")
        ttk.Button(f, text="閉じる", command=self.win.destroy).pack(anchor="e", pady=(12, 0))
        self.fill()
        self.win.lift()
        self.win.focus_force()

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        for r, w, v in self.words.items():
            how = "手動登録" if v.get("how") == "manual" else "自動登録"
            self.tree.insert("", "end", values=(r, w, v["n"], v.get("added", ""), how))

    def remove(self):
        items = self.tree.selection()
        if not items:
            return
        if not messagebox.askyesno(APP_NAME, f"選んだ {len(items)} 語を消しますか？", parent=self.win):
            return
        for it in items:
            r, w = self.tree.item(it, "values")[:2]
            self.words.remove(r, w)
        self.fill()

    def add(self):
        r, w = self.reading.get().strip(), self.word.get().strip()
        if not r or not w:
            return
        if not all("ぁ" <= c <= "ゖ" or c == "ー" for c in r):
            messagebox.showinfo(APP_NAME, "読みはひらがなで入れてください。", parent=self.win)
            return
        self.words.add(r, w, "manual", n=2)  # 手で足した語は初めから先頭に出す
        self.reading.delete(0, "end")
        self.word.delete(0, "end")
        self.fill()

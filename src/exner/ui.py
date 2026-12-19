"""画面: 候補ウィンドウ、オン/オフの表示、設定画面。"""
import os
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk

from . import APP_NAME, __version__, exner_lm, win32
from .config import resource_path
from .history import HISTORY_DIR

FONT = "Yu Gothic UI"
EMOJI_FONT = "Segoe UI Emoji"  # Yu Gothic UI には絵文字が無く、□ になる(tkinter は白黒で描く)
NUM_FONT = "Segoe UI"
INK, SUBTLE, LINE, ACCENT, SELECT_BG = "#16181d", "#8a9099", "#e4e7ea", "#3eb48e", "#e7f6ef"
# ロゴのグラデーション(OKLCH の規則で導いた萌黄→青竹→浅葱、9 色)
BRAND = ("#90bc3d", "#69c13c", "#40c05b", "#3fba7c", "#3eb48e", "#3cae99", "#3aa8a0", "#38a3a7", "#379dad")


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _brand_at(t):
    """グラデーションの 0〜1 の位置の色。"""
    t = min(max(t, 0.0), 1.0) * (len(BRAND) - 1)
    i = min(int(t), len(BRAND) - 2)
    a, b, f = _rgb(BRAND[i]), _rgb(BRAND[i + 1]), t - i
    return tuple(a[k] + (b[k] - a[k]) * f for k in range(3))


def _png(w, h, pixel):
    """pixel(x, y) -> (r, g, b) で RGB の PNG を作り、PhotoImage に渡せる base64 にする(Pillow を使わない)。"""
    import base64
    import struct
    import zlib
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            raw.extend(int(round(v)) for v in pixel(x, y))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))
    return base64.b64encode(png)


def _shape(w, h, layers, bg, n=4):
    """角丸の形を重ねて描く(n×n の点でにじみを付ける)。layers は (内側か判定する関数, 色を返す関数) の並び。"""
    bg = _rgb(bg)
    offs = [(i + 0.5) / n for i in range(n)]

    def pixel(x, y):
        acc = [0.0, 0.0, 0.0]
        for dy in offs:
            for dx in offs:
                px, py, col = x + dx, y + dy, bg
                for inside, color in layers:
                    if inside(px, py):
                        col = color(px, py)
                acc[0] += col[0]
                acc[1] += col[1]
                acc[2] += col[2]
        return [v / (n * n) for v in acc]
    return _png(w, h, pixel)


def _in_round_rect(x0, y0, x1, y1, r):
    def inside(x, y):
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            return False
        cx, cy = min(max(x, x0 + r), x1 - r), min(max(y, y0 + r), y1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r
    return inside


class CandidateWindow:
    """変換候補。入力中の文字の行のすぐ下(入りきらなければ上)に出す。

    寸法は 100% のときの画素(画面の拡大率を掛ける): 幅 104、行の高さ 22、選んだ行は淡い緑の角丸の地と、
    左にロゴのグラデーションの縦線(太さ 3、行の高さの 80%)。下の帯の左にロゴの輪(押すと設定が開く)、右に頁。
    """

    W, ROW, PAD_TOP, PAD_BOTTOM, MARGIN, INSET, NUM_W, GAP, RIGHT = 104, 22, 4, 5, 2.5, 4, 14, 5, 5
    ZOOM = 1.35  # 窓全体の大きさ(上の数字は 1 倍のときの px)。1.0 では小さすぎた

    def __init__(self, root, on_settings=None):
        self.root = root
        self.on_settings = on_settings
        self.base = root.winfo_fpixels("1i") / 96  # メインのモニターの拡大率
        self.s = self.base * self.ZOOM  # 画面の拡大率 × 窓の大きさ。出すモニターに合わせて render で変える
        self.win = tk.Toplevel(root, bg=LINE)
        self.hwnd = win32.make_floating(self.win, click_through=False)
        body = tk.Frame(self.win, bg="#ffffff")
        body.pack(padx=1, pady=1)
        self.segs = tk.Frame(body, bg="#ffffff")
        self.seg_labels = []
        self.canvas = tk.Canvas(body, bg="#ffffff", highlightthickness=0, bd=0)
        self.canvas.pack()
        self.set_scale(self.s)
        self.text_x = 0
        self.visible, self.anchor = False, None

    def set_scale(self, s):
        self.s = s
        self.fonts = {
            "text": (FONT, -self.px(14)),
            "emoji": (EMOJI_FONT, -self.px(13)),
            "num": (NUM_FONT, -self.px(11), "bold"),
            "small": (FONT, -self.px(8.5)),
        }
        self.images = {}  # 作った画像を覚えておく(大きさごと)

    def px(self, v):
        return max(1, int(round(v * self.s)))

    def image(self, key, w, h, make):
        if (key, w, h) not in self.images:
            self.images[(key, w, h)] = tk.PhotoImage(data=make(w, h))
        return self.images[(key, w, h)]

    def selected_row(self, w, h):
        s, sel = self.s, _rgb(SELECT_BG)
        bar_w, top, bottom = 3 * s, h * 0.1, h * 0.9

        def bar_color(x, y):
            return _brand_at((y - top) / max(1.0, bottom - top))
        return _shape(w, h, [(_in_round_rect(0, 0, w, h, 5 * s), lambda x, y: sel),
                             (_in_round_rect(0, top, bar_w, bottom, bar_w / 2), bar_color)], "#ffffff")

    @staticmethod
    def ring(w, h):
        R, r = w / 2, w / 2 * 20 / 30

        def inside(x, y):
            d = ((x - R) ** 2 + (y - R) ** 2) ** 0.5
            return r <= d <= R
        return _shape(w, h, [(inside, lambda x, y: _brand_at((x + y) / (2 * w)))], "#ffffff", n=5)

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
            self.segs.pack(fill="x", padx=self.px(6), pady=(self.px(5), 0), before=self.canvas)
        else:
            self.segs.pack_forget()

        # 入力中の文字があるモニターの作業領域と拡大率に合わせる(マルチディスプレイ)
        area, scale = win32.monitor_at(x, top + h)
        if area is None:
            area = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        s = (scale or self.base) * self.ZOOM
        if abs(s - self.s) > 1e-3:
            self.set_scale(s)
        self.draw(view)
        self.win.update_idletasks()
        w, wh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        L, T, R, B = area
        # 候補の文字が入力中の文字の真下に来るよう、色の線と番号の分だけ左に出す
        px = min(max(L, x - self.text_x - 1), R - w)
        py = top + h + 4  # 下に入りきらなければ入力中の文字の上に出す
        if py + wh > B:
            py = max(T, top - wh - 4)
        self.win.geometry(f"{w}x{wh}+{px}+{py}")
        win32.place(self.hwnd, px, py, w, wh)
        self.visible = True

    def draw(self, view):
        c, P, F = self.canvas, self.px, self.fonts
        c.delete("all")
        cands = view["cands"]
        measure = tkfont.Font(root=self.root, font=F["text"]).measure
        small = tkfont.Font(root=self.root, font=F["small"]).measure
        x_text = self.MARGIN + self.INSET + self.NUM_W + self.GAP
        self.text_x = P(x_text)
        # 幅は 104。長い候補や説明があるときだけ広げる
        need = max([0] + [measure(cand) + (P(14) if ai else 0) + (small(desc) + P(12) if desc else 0)
                          for _, cand, _, ai, desc in cands])
        w = max(P(self.W), P(x_text) + need + P(self.RIGHT + self.MARGIN))
        rh, y = P(self.ROW), P(self.PAD_TOP)
        for n, cand, selected, ai_pick, desc in cands:
            mid = y + rh / 2
            if selected:
                rw = w - 2 * P(self.MARGIN)
                c.create_image(P(self.MARGIN), y, anchor="nw", image=self.image("sel", rw, rh, self.selected_row))
            c.create_text(P(self.MARGIN + self.INSET + self.NUM_W / 2), mid, text=str(n), font=F["num"],
                          fill=ACCENT if selected else SUBTLE)
            emoji = any(ord(ch) >= 0x1F000 or 0x2600 <= ord(ch) <= 0x27BF or ch == "\ufe0f" for ch in cand)
            c.create_text(P(x_text), mid, text=cand, anchor="w", font=F["emoji" if emoji else "text"], fill=INK)
            right = w - P(self.MARGIN + self.RIGHT)
            if ai_pick:  # Exner LM が上に上げた候補: 行の右端、上下のまん中に緑の小さな点
                r = self.s * 2
                c.create_oval(right - 2 * r, mid - r, right, mid + r, fill=ACCENT, outline="")
                right -= 2 * r + P(6)
            if desc:
                c.create_text(right, mid, text=desc, anchor="e", font=F["small"], fill=SUBTLE)
            y += rh
        # 下の帯: 線、左にロゴの輪(押すと設定)、右に頁
        y += P(4)
        c.create_line(0, y, w, y, fill=LINE)
        y += P(4)
        d = P(9)
        foot_h = max(d, P(12))
        hit = c.create_rectangle(0, y - P(3), P(8) + d + P(6), y + foot_h + P(5), outline="", fill="#ffffff")
        ring = c.create_image(P(8), y + foot_h / 2, anchor="w", image=self.image("ring", d, d, self.ring))
        if self.on_settings:
            for item in (ring, hit):
                c.tag_bind(item, "<Button-1>", lambda e: self.on_settings())
                c.tag_bind(item, "<Enter>", lambda e: c.config(cursor="hand2"))
                c.tag_bind(item, "<Leave>", lambda e: c.config(cursor=""))
        info = "  ".join(t for t in (view["note"], view.get("page", "")) if t)
        c.create_text(w - P(8), y + foot_h / 2, text=info, anchor="e", font=F["small"], fill=SUBTLE)
        c.config(width=w, height=y + foot_h + P(self.PAD_BOTTOM))


class ModeFlash:
    """オン/オフを切り替えたとき、入力位置のそばに「あ」「A」を一瞬だけ出す。

    24 角(100% のとき)の白い角丸の板に細い縁。日本語は縁がロゴのグラデーションで「あ」が緑、英字は縁も文字も灰色。
    ほかの IME のように控えめに(2026-12-20 ユーザー「彩度高めの緑が毎回出るのはうざい、白ベースの輪郭緑で」)。
    角の外は透明にする(外の縁はにじませると透明色が混ざるので、にじみは内側の縁だけ)。
    """

    KEY, OFF, OFF_LINE, ON_TEXT = "#ff00fe", "#5b616b", "#c3c8cf", "#2a9877"  # 透明、英字の文字、英字の縁、あ

    def __init__(self, root):
        self.root = root
        s = root.winfo_fpixels("1i") / 96
        self.size = max(16, int(round(24 * s)))
        self.win = tk.Toplevel(root, bg=self.KEY)
        self.hwnd = win32.make_floating(self.win)
        try:
            self.win.attributes("-transparentcolor", self.KEY)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self.win, width=self.size, height=self.size, bg=self.KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        n, r = self.size, self.size * 0.23
        on = self.tile(n, r, s, lambda x, y: _brand_at((x + y) / (2 * n)))
        off = self.tile(n, r, s, lambda x, y: _rgb(self.OFF_LINE))
        self.tiles = {True: tk.PhotoImage(data=on), False: tk.PhotoImage(data=off)}
        self.font = (FONT, -int(round(15 * s)), "bold")
        self.timer = None

    def tile(self, n, r, s, line):
        """白い角丸に太さ 1.5 (100% のとき) の縁。"""
        bw = max(1.0, 1.5 * s)
        outer, inner = _in_round_rect(0, 0, n, n, r), _in_round_rect(bw, bw, n - bw, n - bw, max(0.0, r - bw))
        key, white, k = _rgb(self.KEY), (255, 255, 255), 4
        offs = [(i + 0.5) / k for i in range(k)]

        def pixel(x, y):
            if not outer(x + 0.5, y + 0.5):
                return key
            acc = [0.0, 0.0, 0.0]
            for dy in offs:
                for dx in offs:
                    col = white if inner(x + dx, y + dy) else line(x + dx, y + dy)
                    for i in range(3):
                        acc[i] += col[i]
            return [v / (k * k) for v in acc]
        return _png(n, n, pixel)

    def show(self, enabled, rect=None):
        c, n = self.canvas, self.size
        c.delete("all")
        c.create_image(0, 0, anchor="nw", image=self.tiles[bool(enabled)])
        c.create_text(n / 2, n / 2, text="あ" if enabled else "A", font=self.font,
                      fill=self.ON_TEXT if enabled else self.OFF)
        self.win.update_idletasks()
        if rect:
            x, top, h = rect[0], rect[1], rect[3] - rect[1]
        else:
            x, top, h = win32.caret_rect()
        w, wh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        area, _ = win32.monitor_at(x, top + h)
        y = top + h + 6
        if area:  # 入力中の文字があるモニターの中に収める
            x = min(max(area[0], x), area[2] - w)
            if y + wh > area[3]:
                y = max(area[1], top - wh - 6)
        self.win.geometry(f"{w}x{wh}+{x}+{y}")
        win32.place(self.hwnd, x, y, w, wh)
        if self.timer:
            self.root.after_cancel(self.timer)
        self.timer = self.root.after(700, lambda: win32.hide(self.hwnd))


def engine_status():
    """いま使っている変換モデルの説明(設定画面に出す)。"""
    model = exner_lm.get()
    if model:
        where = {"DmlExecutionProvider": "GPU", "CUDAExecutionProvider": "GPU"}.get(model.provider, "CPU")
        return f"モデル: {model.name}（{where} で動作）"
    if exner_lm.loading():
        return "モデル: 読み込み中"
    return "モデル: Exner LM が見つからないので、前の方式（GPT-2 で並べ替え）で動いています"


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
                       "（胎脂が残る → 胎脂、それに対して → 対して）。").pack(anchor="w", pady=(2, 6))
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
        cols = ("reading", "word", "added", "how")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=12, selectmode="extended")
        for c, title, w in zip(cols, ("読み", "語", "登録日", "登録のしかた"), (130, 130, 90, 90)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=w, anchor="w")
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
            self.tree.insert("", "end", values=(r, w, v.get("added", ""), how))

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

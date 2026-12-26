"""画面: 候補ウィンドウ、オン/オフの表示、自動登録の知らせ、設定画面。"""
import math
import os
import re
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import filedialog, ttk

from . import APP_NAME, __version__, color_emoji, dictio, exner_lm, feedback, romaji, win32
from .config import (
    ALPHA_WIDTHS,
    ALT_TAP_MODES,
    BRACKET_MODES,
    CANDIDATE_SIZES,
    CTRL_SPACE_MODES,
    DIGIT_WIDTHS,
    HENKAN_MODES,
    KEYMAP_PRESETS,
    PUNCT_MODES,
    ROMAJI_TABLE_PATH,
    SLASH_MODES,
    SPACE_MODES,
    SYMBOL_WIDTHS,
    WAVE_MODES,
    resource_path,
)

FONT = "Yu Gothic UI"
EMOJI_FONT = "Segoe UI Emoji"  # Yu Gothic UI には絵文字が無く、□ になる(tkinter は白黒で描くので color_emoji で画像にする)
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


def _png(w, h, pixel, band=None):
    """pixel(x, y) -> (r, g, b) で RGB の PNG を作り、PhotoImage に渡せる base64 にする(Pillow を使わない)。

    band を渡すと、端から band 画素より内側の行・列は同じ色が続くものとして 1 本だけ計算して繰り返す
    (角丸の四角など。1 画素ずつ Python で計算すると大きなカードで数秒かかるため)。"""
    import base64
    import struct
    import zlib
    m = w + h if band is None else int(band) + 2

    def row(y):
        xs = range(w) if 2 * m >= w else list(range(m)) + [None] + list(range(w - m, w))
        out = bytearray()
        for x in xs:
            if x is None:
                out.extend(bytes(int(round(v)) for v in pixel(m, y)) * (w - 2 * m))
            else:
                out.extend(int(round(v)) for v in pixel(x, y))
        return bytes(out)
    rows, mid = [], None
    for y in range(h):
        if 2 * m < h and m <= y < h - m:
            mid = mid or row(m)
            rows.append(b"\0" + mid)
        else:
            rows.append(b"\0" + row(y))
    raw = b"".join(rows)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return base64.b64encode(png)


def _shape(w, h, layers, bg, n=4, band=None):
    """角丸の形を重ねて描く(n×n の点でにじみを付ける)。layers は (内側か判定する関数, 色を返す関数) の並び。
    色が一様で、端から band 画素より内側が縦横に同じ並びになる形(角丸の四角)は band を渡すと速い。"""
    bg = _rgb(bg)
    offs = [(i + 0.5) / n for i in range(n)]

    def top(px, py):
        k = -1
        for i, (inside, _) in enumerate(layers):
            if inside(px, py):
                k = i
        return k

    def pixel(x, y):
        # 四隅が同じ層なら、画素はまるごとその層の中(形はどれも凸)。真ん中の 1 点で色を決める
        k = top(x, y)
        if k == top(x + 1, y) == top(x, y + 1) == top(x + 1, y + 1):
            return bg if k < 0 else layers[k][1](x + 0.5, y + 0.5)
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
    return _png(w, h, pixel, band)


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
    「文脈で並べ替えました」は出さない(2026-12-22 ユーザー決定。幅 104 に収まらず輪に重なっていた)。
    """

    W, ROW, PAD_TOP, PAD_BOTTOM, MARGIN, INSET, NUM_W, GAP, RIGHT = 104, 22, 4, 5, 2.5, 4, 14, 5, 5
    ZOOM = 1.15  # 窓全体の大きさ(上の数字は 1 倍のときの px)。1.0 は小さすぎ、1.35 は大きすぎた

    def __init__(self, root, on_settings=None, size=None, on_pick=None, on_seg=None, on_page=None):
        self.root = root
        self.on_settings = on_settings
        self.on_pick = on_pick
        self.on_seg = on_seg
        self.on_page = on_page
        # 設定の「候補ウィンドウの大きさ」の倍率を返す関数(標準 1.0)。ZOOM にさらに掛ける
        self.size = size or (lambda: 1.0)
        self.base = root.winfo_fpixels("1i") / 96  # メインのモニターの拡大率
        # 画面の拡大率 × 窓の大きさ × 設定の倍率。出すモニターと設定に合わせて render で変える
        self.s = self.base * self.ZOOM * self.size()
        self.win = tk.Toplevel(root, bg=LINE)
        self.hwnd = win32.make_floating(self.win, click_through=False)
        body = tk.Frame(self.win, bg="#ffffff")
        body.pack(padx=1, pady=1)
        self.segs = tk.Frame(body, bg="#ffffff")
        self.seg_labels = []
        self.canvas = tk.Canvas(body, bg="#ffffff", highlightthickness=0, bd=0)
        self.canvas.pack()
        self.win.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.set_scale(self.s)
        self.text_x = 0
        self.visible, self.anchor = False, None

    def _on_wheel(self, e):
        if self.on_page and getattr(e, "delta", 0):
            self.on_page(-1 if e.delta > 0 else 1)

    def set_scale(self, s):
        self.s = s
        self.fonts = {
            "text": (FONT, -self.px(14)),
            "emoji": (EMOJI_FONT, -self.px(13)),
            "num": (NUM_FONT, -self.px(11), "bold"),
            "small": (FONT, -self.px(8.5)),
            "seg": (FONT, -self.px(10.4)),  # 文節の表示(前は 9pt 固定で、拡大率の違うモニターや設定の大きさに付いてこなかった)
        }
        self.images = {}  # 作った画像を覚えておく(大きさごと)

    def px(self, v):
        return max(1, int(round(v * self.s)))

    def image(self, key, w, h, make):
        if (key, w, h) not in self.images:
            self.images[(key, w, h)] = tk.PhotoImage(data=make(w, h))
        return self.images[(key, w, h)]

    @staticmethod
    def is_emoji(cand):
        return any(ord(ch) >= 0x1F000 or 0x2600 <= ord(ch) <= 0x27BF or ch == "\ufe0f" for ch in cand)

    def emoji_image(self, cand):
        """カラーの絵文字の画像(PhotoImage)。描けないときは None。"""
        size = self.px(13)
        key = ("emoji", cand, size)
        if key not in self.images:
            got = color_emoji.render(cand, size, EMOJI_FONT)
            if len([k for k in self.images if k[0] == "emoji"]) > 400:  # 頁をめくり続けても増えすぎないように
                self.images = {k: v for k, v in self.images.items() if k[0] != "emoji"}
            self.images[key] = tk.PhotoImage(data=got[2]) if got else None
        return self.images[key]

    def selected_row(self, w, h):
        s, sel = self.s, _rgb(SELECT_BG)
        bar_w, top, bottom = 3 * s, h * 0.1, h * 0.9

        def bar_color(x, y):
            return _brand_at((y - top) / max(1.0, bottom - top))
        return _shape(w, h, [(_in_round_rect(0, 0, w, h, 5 * s), lambda x, y: sel),
                             (_in_round_rect(0, top, bar_w, bottom, bar_w / 2), bar_color)], "#ffffff")

    @staticmethod
    def ring(w, h, bg="#ffffff"):
        R, r = w / 2, w / 2 * 20 / 30

        def inside(x, y):
            d = ((x - R) ** 2 + (y - R) ** 2) ** 0.5
            return r <= d <= R
        return _shape(w, h, [(inside, lambda x, y: _brand_at((x + y) / (2 * w)))], bg, n=5)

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

        # 入力中の文字があるモニターの作業領域と拡大率、設定の大きさに合わせる(マルチディスプレイ)
        area, scale = win32.monitor_at(x, top + h)
        if area is None:
            area = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        s = (scale or self.base) * self.ZOOM * self.size()
        if abs(s - self.s) > 1e-3:
            self.set_scale(s)

        # 文節が複数あるときだけ、どの文節を選んでいるかを小さく出す
        if view["segs"]:
            while len(self.seg_labels) < len(view["segs"]):
                idx_new = len(self.seg_labels)
                lab_new = tk.Label(self.segs, padx=3, pady=1, bd=0, cursor="hand2")
                lab_new.bind("<Button-1>", lambda e, k=idx_new: self.on_seg and self.on_seg(k))
                self.seg_labels.append(lab_new)
            for i, lab in enumerate(self.seg_labels):
                if i < len(view["segs"]):
                    text, focus = view["segs"][i]
                    lab.config(text=text, font=self.fonts["seg"], bg=SELECT_BG if focus else "#ffffff",
                              fg=INK if focus else SUBTLE)
                    lab.pack(side="left")
                else:
                    lab.pack_forget()
            self.segs.pack(fill="x", padx=self.px(6), pady=(self.px(5), 0), before=self.canvas)
        else:
            self.segs.pack_forget()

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
        # 絵文字はカラーの画像にして置く(描けなければ白黒の文字のまま)
        pics = {cand: self.emoji_image(cand) for _, cand, _, _, _ in cands if self.is_emoji(cand)}
        # 幅は 104。長い候補や説明があるときだけ広げる
        need = max([0] + [(pics[cand].width() if pics.get(cand) else measure(cand)) + (P(14) if ai else 0)
                          + (small(desc) + P(12) if desc else 0) for _, cand, _, ai, desc in cands])
        w = max(P(self.W), P(x_text) + need + P(self.RIGHT + self.MARGIN))
        rh, y = P(self.ROW), P(self.PAD_TOP)
        for row_idx, (n, cand, selected, ai_pick, desc) in enumerate(cands):
            mid = y + rh / 2
            row_tag = f"cand_row_{row_idx}"
            c.create_rectangle(0, y, w, y + rh, outline="", fill="", tags=(row_tag,))
            if selected:
                rw = w - 2 * P(self.MARGIN)
                c.create_image(P(self.MARGIN), y, anchor="nw",
                               image=self.image("sel", rw, rh, self.selected_row), tags=(row_tag,))
            c.create_text(P(self.MARGIN + self.INSET + self.NUM_W / 2), mid, text=str(n), font=F["num"],
                          fill=ACCENT if selected else SUBTLE, tags=(row_tag,))
            if pics.get(cand):
                c.create_image(P(x_text) - 1, mid, anchor="w", image=pics[cand], tags=(row_tag,))  # 画像の左に 1px の余白がある
            else:
                c.create_text(P(x_text), mid, text=cand, anchor="w", font=F["emoji" if cand in pics else "text"],
                              fill=INK, tags=(row_tag,))
            right = w - P(self.MARGIN + self.RIGHT)
            if ai_pick:  # Exner LM が上に上げた候補: 行の右端、上下のまん中に緑の小さな点
                r = self.s * 2
                c.create_oval(right - 2 * r, mid - r, right, mid + r, fill=ACCENT, outline="", tags=(row_tag,))
                right -= 2 * r + P(6)
            if desc:
                c.create_text(right, mid, text=desc, anchor="e", font=F["small"], fill=SUBTLE, tags=(row_tag,))
            if self.on_pick:
                c.tag_bind(row_tag, "<Button-1>", lambda e, k=row_idx: self.on_pick(k))
                c.tag_bind(row_tag, "<Enter>", lambda e: c.config(cursor="hand2"))
                c.tag_bind(row_tag, "<Leave>", lambda e: c.config(cursor=""))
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
        c.create_text(w - P(8), y + foot_h / 2, text=view.get("page", ""), anchor="e", font=F["small"], fill=SUBTLE)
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
        self.win = tk.Toplevel(root, bg=self.KEY)
        self.hwnd = win32.make_floating(self.win)
        try:
            self.win.attributes("-transparentcolor", self.KEY)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self.win, bg=self.KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.s, self.cache = None, {}
        self.set_scale(root.winfo_fpixels("1i") / 96)
        self.timer = None

    def set_scale(self, s):
        """出すモニターの拡大率に合わせて板を作る(拡大率ごとに一度だけ)。"""
        self.s = s
        if s not in self.cache:
            n = max(16, int(round(24 * s)))
            r = n * 0.23
            on = self.tile(n, r, s, lambda x, y: _brand_at((x + y) / (2 * n)))
            off = self.tile(n, r, s, lambda x, y: _rgb(self.OFF_LINE))
            self.cache[s] = (n, {True: tk.PhotoImage(data=on), False: tk.PhotoImage(data=off)},
                             (FONT, -int(round(15 * s)), "bold"))
        self.size, self.tiles, self.font = self.cache[s]
        self.canvas.config(width=self.size, height=self.size)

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
        if rect:
            x, top, h = rect[0], rect[1], rect[3] - rect[1]
        else:
            x, top, h = win32.caret_rect()
        area, scale = win32.monitor_at(x, top + h)
        if scale and abs(scale - self.s) > 1e-3:
            self.set_scale(scale)
        c, n = self.canvas, self.size
        c.delete("all")
        c.create_image(0, 0, anchor="nw", image=self.tiles[bool(enabled)])
        c.create_text(n / 2, n / 2, text="あ" if enabled else "A", font=self.font,
                      fill=self.ON_TEXT if enabled else self.OFF)
        self.win.update_idletasks()
        w, wh = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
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


class WordFlash:
    """自動ユーザー辞書登録で語を覚えたとき、入力位置のそばに「胎脂(たいし)   自動登録」を出す。
    語は太字、読みと「自動登録」は小さい灰色(2026-12-23 ユーザー決定、macOS の知らせと同じ文と見た目)。

    白い角丸の板にロゴのグラデーションの細い縁(オン/オフの「あ」と同じ作り)、左にロゴの輪。
    出るときに輪からロゴの色の粒が散り、板は下から少し浮き上がって現れ、約 2 秒で薄れて消える。
    マウスは素通しで、打っている手は止めない。寸法は 100% のときの画素(画面の拡大率を掛ける)。
    """

    KEY = ModeFlash.KEY  # 透明にする色
    H, R, PAD_L, RING, GAP, PAD_R, MARGIN = 32, 10, 8, 18, 8, 13, 16  # 板の高さ・角・余白・輪・間・右の余白・粒の余白
    SHOW, HOLD, FADE, FRAME = 180, 2000, 320, 16  # 現れる・出しておく・薄れる時間(ミリ秒)、1 コマの間隔
    BURST = (40, 620)  # 粒が散る始めと終わり(ミリ秒)
    MAX_WORD = 16  # これより長い語は切って「…」

    def __init__(self, root):
        self.root = root
        self.win = tk.Toplevel(root, bg=self.KEY)
        self.hwnd = win32.make_floating(self.win, rounded=False)  # 透明な余白の縁に Windows 11 の枠が出ていた
        try:
            self.win.attributes("-transparentcolor", self.KEY)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self.win, bg=self.KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.s, self.cache, self.timer = None, {}, None
        self.set_scale(root.winfo_fpixels("1i") / 96)

    def px(self, v):
        return max(1, int(round(v * self.s)))

    def set_scale(self, s):
        self.s = s
        self.fonts = {"word": (FONT, -self.px(13), "bold"), "read": (FONT, -self.px(11))}

    def board(self, w, h):
        """板の画像(粒の余白を含む窓全体)。外は透明色、外の縁はにじませない(透明色が混ざるため)。"""
        key = (w, h, self.s)
        if key in self.cache:
            return self.cache[key]
        s, m = self.s, self.px(self.MARGIN)
        x0, y0, x1, y1 = m, m, w - m, h - m
        bw = max(1.0, 1.5 * s)
        outer = _in_round_rect(x0, y0, x1, y1, self.R * s)
        inner = _in_round_rect(x0 + bw, y0 + bw, x1 - bw, y1 - bw, max(0.0, self.R * s - bw))
        cx, cy = x0 + self.PAD_L * s + self.RING * s / 2, (y0 + y1) / 2
        ro, ri = self.RING * s / 2, self.RING * s / 2 * 20 / 30  # ロゴの輪と同じ太さの比

        def ring(x, y):
            d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            return ri <= d <= ro

        def color(x, y):
            if not inner(x, y):
                return _brand_at((x - x0) / max(1.0, x1 - x0))
            if ring(x, y):
                return _brand_at((x - cx + ro + y - cy + ro) / (4 * ro))
            return (255, 255, 255)

        def which(x, y):
            return 0 if not inner(x, y) else (1 if ring(x, y) else 2)
        k, keyc = 4, _rgb(self.KEY)
        offs = [(i + 0.5) / k for i in range(k)]

        def pixel(x, y):
            if not outer(x + 0.5, y + 0.5):
                return keyc
            if which(x, y) == which(x + 1, y) == which(x, y + 1) == which(x + 1, y + 1) == 2:
                return (255, 255, 255)
            acc = [0.0, 0.0, 0.0]
            for dy in offs:
                for dx in offs:
                    col = color(x + dx, y + dy)
                    for i in range(3):
                        acc[i] += col[i]
            return [v / (k * k) for v in acc]
        # 外の余白は透明色だけなので、板の上下の帯の外は 1 行で済む(_png の band は使えない: 縁の色が横に変わる)
        img = tk.PhotoImage(data=_png(w, h, pixel))
        if len(self.cache) > 16:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = img
        return img

    def show(self, word, reading, rect=None):
        if rect:
            x, top, h = rect[0], rect[1], rect[3] - rect[1]
        else:
            x, top, h = win32.caret_rect()
        area, scale = win32.monitor_at(x, top + h)
        if scale and abs(scale - self.s) > 1e-3:
            self.set_scale(scale)
        if len(word) > self.MAX_WORD:
            word = word[:self.MAX_WORD - 1] + "…"
        if len(reading) > self.MAX_WORD:
            reading = reading[:self.MAX_WORD - 1] + "…"
        parts = [(word, "word", INK), (f"({reading})", "read", SUBTLE), ("   自動登録", "read", SUBTLE)]  # macOS と同じ
        widths = [tkfont.Font(root=self.root, font=self.fonts[f]).measure(t) for t, f, _ in parts]
        s, m = self.s, self.px(self.MARGIN)
        bh = self.px(self.H)
        tx = self.px(self.PAD_L + self.RING + self.GAP)
        bwid = tx + sum(widths) + self.px(self.PAD_R)
        bwid += (-bwid) % self.px(4)  # 幅を 4 の倍数にそろえて、作った板を使い回しやすくする
        w, wh = bwid + 2 * m, bh + 2 * m
        c = self.canvas
        c.delete("all")
        c.config(width=w, height=wh)
        c.create_image(0, 0, anchor="nw", image=self.board(w, wh))
        cy = m + bh / 2
        cx = m + self.PAD_L * s + self.RING * s / 2
        self.center = (cx, cy)
        # 輪から広がる波紋(ロゴの青竹色)と、まわりに散る粒 10 個(星とまるを交互に、ロゴの 9 色を順に)
        self.pulse = c.create_oval(cx, cy, cx, cy, outline=BRAND[4], width=0)
        self.sparks = []
        for i in range(10):
            a = 2 * math.pi * (i / 10) + (0.3 if i % 2 else 0.0)
            dist = (16 if i % 2 else 24) * s * (0.55 if math.cos(a) > 0.3 else 1.0)  # 右は字に重なるので短く
            col = "#{:02x}{:02x}{:02x}".format(*(int(v) for v in _brand_at(i / 9)))
            item = (c.create_polygon(cx, cy, cx, cy, fill=col, outline="") if i % 2 == 0
                    else c.create_oval(cx, cy, cx, cy, fill=col, width=0))
            self.sparks.append((item, i % 2 == 0, math.cos(a), math.sin(a), dist))
        tx += m
        for (t, f, col), tw in zip(parts, widths):
            c.create_text(tx, cy, text=t, font=self.fonts[f], fill=col, anchor="w")
            tx += tw
        # 置く場所: 入力中の行のすぐ下、板の左端を入力位置にそろえる。入らなければ行の上
        self.win.update_idletasks()
        px, py = x - m, top + h + 6 - m
        if area:
            px = min(max(area[0] - m, px), area[2] - w + m)
            if py + wh - m > area[3]:
                py = max(area[1] - m, top - wh + m - 6)
        self.pos, self.size = (px, py), (w, wh)
        self.lift = self.px(6)
        self.set_alpha(0.0)
        self.win.geometry(f"{w}x{wh}+{px}+{py + self.lift}")
        win32.place(self.hwnd, px, py + self.lift, w, wh)
        if self.timer:
            self.root.after_cancel(self.timer)
        self.t0 = time.monotonic()
        self.step()

    def set_alpha(self, a):
        try:
            self.win.attributes("-alpha", max(0.0, min(0.99, a)))
        except tk.TclError:
            pass

    def step(self):
        ms = (time.monotonic() - self.t0) * 1000
        px, py = self.pos
        w, wh = self.size
        end = self.SHOW + self.HOLD + self.FADE
        if ms >= end:
            self.timer = None
            win32.hide(self.hwnd)
            return
        if ms < self.SHOW:  # 下から浮き上がりながら現れる
            f = 1 - (1 - ms / self.SHOW) ** 3
            self.set_alpha(f)
            dy = int(round(self.lift * (1 - f)))
            win32.place(self.hwnd, px, py + dy, w, wh)
        elif ms < self.SHOW + self.FRAME * 2:
            self.set_alpha(1.0)
            win32.place(self.hwnd, px, py, w, wh)
        elif ms > self.SHOW + self.HOLD:  # 薄れて消える
            self.set_alpha(1 - (ms - self.SHOW - self.HOLD) / self.FADE)
        b0, b1 = self.BURST
        cx, cy = self.center
        ring = self.RING * self.s / 2
        t = (ms - b0) / (b1 - b0)
        if 0 < t < 0.75:  # 波紋: 輪の大きさから 2 倍まで広がりながら細くなる
            u = t / 0.75
            r = ring * (1 + 1.1 * (1 - (1 - u) ** 2))
            self.canvas.coords(self.pulse, cx - r, cy - r, cx + r, cy + r)
            self.canvas.itemconfigure(self.pulse, width=max(1.0, 2.6 * self.s * (1 - u)), state="normal")
        else:
            self.canvas.itemconfigure(self.pulse, state="hidden")
        for item, star, dx, dy, dist in self.sparks:
            if not 0 < t < 1:
                self.canvas.itemconfigure(item, state="hidden")
                continue
            d = ring + dist * (1 - (1 - t) ** 3)
            x, y = cx + dx * d, cy + dy * d
            if star:  # 4 つ角の星。少し回りながら縮む
                r = 4.6 * self.s * (1 - t) ** 0.8
                spin = 1.2 * t
                pts = []
                for j in range(8):
                    a = spin + j * math.pi / 4
                    rr = r if j % 2 == 0 else r * 0.32
                    pts += [x + rr * math.cos(a), y + rr * math.sin(a)]
                self.canvas.coords(item, *pts)
            else:
                r = 2.2 * self.s * (1 - t) ** 0.7
                self.canvas.coords(item, x - r, y - r, x + r, y + r)
            self.canvas.itemconfigure(item, state="normal")
        self.timer = self.root.after(self.FRAME, self.step)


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
    """設定とユーザー辞書の窓(インストーラーと同じ見た目)。左に一覧、右に白いカード、オン・オフはスイッチ。

    左の一覧と右の中身を 2 枚の Canvas に描く(角丸・スイッチ・ボタンは画像)。入力欄と辞書の一覧だけ部品を埋め込む。
    大きさは 760×540(100% のとき)の横長で固定し、中身が入りきらないときは右側だけスクロールする(mac の設定のように)。

    拡大率は開くモニター(マウスのあるモニター)の今の値を Windows に聞く。Tk の winfo_fpixels("1i") は
    サインインしたときのメインのモニターの値のままで、4K(200%)から 1080p(100%)に替えたあとや
    拡大率の違うモニターでは 2 倍の大きさで出ていた(2026-12-21 ユーザー「1080p だとビビるくらい大きい」)。
    別のモニターへ動かしたら、そのモニターの拡大率で描き直す。
    """

    W, H, NAV_W = 760, 540, 190
    TOP = 24  # 右の見出しの上端
    # 灰色の文字は使わない(2026-12-20 ユーザー「灰色文字全部消す」)。説明文は出さず、見出しなども墨で
    BG, NAV_BG, CARD_LINE, ROW_LINE, SUB = "#f4f5f7", "#eceef1", "#e4e7ea", "#eef0f2", INK
    PAGES = [("general", "全般"), ("keys", "入力とキー"), ("dict", "ユーザー辞書"), ("about", "Exner について")]

    def __init__(self, root, app, welcome=False, page="general", prefill=""):
        self.app, self.welcome, self.page = app, welcome, page
        self.dict_pos = "名詞"
        self.prefill_word = prefill or ""
        self.win = tk.Toplevel(root, bg=self.BG)
        self.win.withdraw()  # 中身と位置が決まるまで出さない(左上に空の窓が見えないように)
        self.win.title(f"{APP_NAME} の設定")
        self.win.resizable(False, False)
        try:
            self.win.iconbitmap(resource_path("assets", "app.ico"))
        except tk.TclError:
            pass
        self.root = root
        area, scale = win32.cursor_monitor()
        if area is None:
            area = (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
        self.s = self.fit(scale, area)
        self.nav = tk.Canvas(self.win, bg=self.NAV_BG, highlightthickness=0, bd=0)
        self.body = tk.Canvas(self.win, bg=self.BG, highlightthickness=0, bd=0)
        self.size_canvases()
        self.nav.pack(side="left", fill="y")
        self.body.pack(side="left", fill="both", expand=True)
        self.c = self.body
        self.win.bind("<MouseWheel>", self.wheel)
        self.win.bind("<Configure>", self.moved)
        self.images, self.widgets, self.selected = {}, [], set()
        self.dialog = self.toast = None
        self.rescale_job = None
        self.draw()
        self.win.update_idletasks()
        win32.fix_frame_size(self.win, lambda: self.want)
        L, T, R, B = area
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        self.win.geometry(f"+{L + max(0, (R - L - w) // 2)}+{T + max(0, (B - T - h) // 3)}")
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    # ---- 拡大率
    def fit(self, scale, area):
        """モニターの拡大率。わからなければ Tk の値。窓がモニターの作業領域に入りきらないときは縮める。"""
        s = scale or self.root.winfo_fpixels("1i") / 96
        L, T, R, B = area
        return max(0.5, min(s, (R - L) * 0.95 / self.W, (B - T) * 0.9 / self.H))

    def size_canvases(self):
        self.want = (self.P(self.NAV_W) + self.P(self.W - self.NAV_W), self.P(self.H))  # fix_frame_size に渡す中身の大きさ
        self.nav.config(width=self.P(self.NAV_W), height=self.P(self.H))
        self.body.config(width=self.P(self.W - self.NAV_W), height=self.P(self.H), yscrollincrement=self.P(24))

    def moved(self, e):
        """窓を動かしたら(拡大率の違うモニターへ移ったかを)少し待ってから確かめる。"""
        if e.widget is self.win:
            self.place_dialog()
            if self.toast:
                self.toast.destroy()
                self.toast = None
            if self.rescale_job:
                self.win.after_cancel(self.rescale_job)
            self.rescale_job = self.win.after(200, self.check_monitor)

    def check_monitor(self):
        self.rescale_job = None
        if not self.win.winfo_exists():
            return
        x = self.win.winfo_rootx() + self.win.winfo_width() // 2
        y = self.win.winfo_rooty() + self.win.winfo_height() // 2
        area, scale = win32.monitor_at(x, y)
        if area is None or scale is None:
            return
        s = self.fit(scale, area)
        if abs(s - self.s) >= 0.01:
            top = self.body.yview()[0]
            self.s = s
            self.size_canvases()
            self.draw()
            self.body.yview_moveto(top)
            self.win.update_idletasks()
        # 注: Tk は外枠をメインのモニターの拡大率で計算するので、拡大率の違うモニターでは外枠が 8 px ほど大きくなり、
        # ドラッグのたびに窓が広がり続けた(175% の 4K がメインのとき 100% の 1080p で)。win32.fix_frame_size で
        # Windows に渡す大きさを、その窓の拡大率での外枠に直している

    # ---- 描く道具
    def P(self, v):
        return int(round(v * self.s))

    def font(self, size, bold=False, family=FONT):
        return (family, -self.P(size), "bold") if bold else (family, -self.P(size))

    def image(self, key, w, h, make):
        if (key, w, h) not in self.images:
            self.images[(key, w, h)] = tk.PhotoImage(data=make(w, h))
        return self.images[(key, w, h)]

    def rrect(self, x, y, w, h, r, fill, bg, line=None, tags=()):
        """角丸の四角(画像)。line があれば 1px の縁。x, y, w, h は 100% のときの値。"""
        W, H, R, s = self.P(w), self.P(h), r * self.s, self.s

        def make(W, H):
            layers = []
            if line:
                layers.append((_in_round_rect(0, 0, W, H, R), lambda a, b: _rgb(line)))
                layers.append((_in_round_rect(s, s, W - s, H - s, max(0, R - s)), lambda a, b: _rgb(fill)))
            else:
                layers.append((_in_round_rect(0, 0, W, H, R), lambda a, b: _rgb(fill)))
            return _shape(W, H, layers, bg, band=R + s)
        img = self.image(("rr", r, fill, bg, line), W, H, make)
        return self.c.create_image(self.P(x), self.P(y), anchor="nw", image=img, tags=tags)

    def text(self, x, y, txt, size=12, color=INK, bold=False, anchor="nw", width=None, tags=()):
        if width:
            txt = self.wrap(txt, self.font(size, bold), self.P(width))
        return self.c.create_text(self.P(x), self.P(y), text=txt, anchor=anchor, fill=color, tags=tags,
                                  font=self.font(size, bold))

    def wrap(self, txt, font, width):
        """日本語の文を折り返す。Tk に任せると半角スペースでしか折らず「1 日 1」で切れたり、
        英単語の途中(Ente/r)で切れたりするので、和文は 1 文字ごと、英数字の語はまとめて、
        句読点・閉じ括弧は行の頭に来ないように折る。"""
        f = tkfont.Font(root=self.win, font=font)
        lines, cur = [], ""
        for tok in re.findall(r"[A-Za-z0-9.+/_-]+|.", txt):
            if cur and f.measure((cur + tok).rstrip()) > width and tok != " ":
                if tok in "、。，．）」』】・…ー" and len(cur) > 1:  # 行頭禁則: 前の 1 文字ごと次の行へ
                    lines.append(cur[:-1].rstrip())
                    cur = cur[-1]
                else:
                    lines.append(cur.rstrip())
                    cur = ""
            if cur or tok != " ":
                cur += tok
        lines.append(cur.rstrip())
        return "\n".join(lines)

    def bottom(self, item):
        return self.c.bbox(item)[3] / self.s

    def click(self, tag, command):
        c = self.c
        c.tag_bind(tag, "<Button-1>", lambda e: command())
        c.tag_bind(tag, "<Enter>", lambda e: c.config(cursor="hand2"))
        c.tag_bind(tag, "<Leave>", lambda e: c.config(cursor=""))

    def toggle(self, x, y, on, command, bg="#ffffff"):
        """スイッチ(38×22)。x, y は右上。"""
        W, H, s = self.P(38), self.P(22), self.s

        def make(W, H):
            track = _rgb(ACCENT if on else "#c9ced4")
            kx = W - 11 * s if on else 11 * s
            return _shape(W, H, [(_in_round_rect(0, 0, W, H, H / 2), lambda a, b: track),
                                 (lambda a, b: (a - kx) ** 2 + (b - H / 2) ** 2 <= (8 * s) ** 2,
                                  lambda a, b: (255, 255, 255))], bg)
        tag = f"tg{len(self.widgets)}_{x}_{y}"
        self.c.create_image(self.P(x - 38), self.P(y), anchor="nw", tags=(tag,),
                            image=self.image(("tg", on, bg), W, H, make))
        self.click(tag, command)

    def pill(self, x, y, label, command, primary=False, bg="#ffffff", anchor="ne"):
        """丸いボタン。x, y は anchor の位置(既定は右上)。幅を返す。"""
        f = tkfont.Font(root=self.win, font=self.font(12.5, primary))
        w = f.measure(label) / self.s + 32
        h = 30
        x0 = x - w if anchor == "ne" else x
        tag = f"pl{label}_{x}_{y}"

        def make(W, H):
            if primary:
                return _shape(W, H, [(_in_round_rect(0, 0, W, H, H / 2), lambda a, b: _brand_at((a + b) / (W + H)))], bg)
            s = self.s
            return _shape(W, H, [(_in_round_rect(0, 0, W, H, H / 2), lambda a, b: _rgb("#d5d9de")),
                                 (_in_round_rect(s, s, W - s, H - s, H / 2 - s), lambda a, b: (255, 255, 255))], bg,
                          band=H / 2 + s)
        self.c.create_image(self.P(x0), self.P(y), anchor="nw", tags=(tag,),
                            image=self.image(("pl", primary, bg), self.P(w), self.P(h), make))
        self.text(x0 + w / 2, y + h / 2, label, 12.5, "#ffffff" if primary else INK, primary, anchor="center", tags=(tag,))
        self.click(tag, command)
        return w

    def segmented(self, x, y, options, current, command, bg="#ffffff"):
        """いくつかから 1 つを選ぶ横並びのボタン(高さ 28)。x, y は右上。options は (キー, 名前) の並び。
        灰色の地に、選んでいるものだけ白い角丸(細い縁)。押すと command(キー)。"""
        f = tkfont.Font(root=self.win, font=self.font(12.5))
        widths = [max(44, f.measure(name) / self.s + 26) for _, name in options]
        total, h = sum(widths) + 4, 28
        x0 = x - total
        self.rrect(x0, y, total, h, 8, self.NAV_BG, bg)
        cx = x0 + 2
        for (key, name), sw in zip(options, widths):
            tag = f"sg{key}_{x}_{y}"
            if key == current:
                self.rrect(cx, y + 2, sw, h - 4, 6, "#ffffff", self.NAV_BG, self.CARD_LINE, tags=(tag,))
            else:
                self.c.create_rectangle(self.P(cx), self.P(y + 2), self.P(cx + sw), self.P(y + h - 2),
                                        fill="", outline="", tags=(tag,))
            self.text(cx + sw / 2, y + h / 2, name, 12.5, INK, key == current, anchor="center", tags=(tag,))
            if key != current:
                self.click(tag, lambda k=key: command(k))
            cx += sw
        return total

    def card(self, x, y, w, rows):
        """白いカード。rows は draw(x, y, w) -> 下端 の並び。下端を返す。"""
        first = len(self.c.find_all())
        top, cy = y, y
        for i, row in enumerate(rows):
            if i:
                self.c.create_line(self.P(x + 1), self.P(cy), self.P(x + w - 1), self.P(cy), fill=self.ROW_LINE)
            cy = row(x + 18, cy + 14, w - 36) + 14
        bg = self.rrect(x, top, w, cy - top, 8, "#ffffff", self.BG, self.CARD_LINE)
        items = self.c.find_all()
        if len(items) > first + 1:
            self.c.tag_lower(bg, items[first])
        return cy

    def srow(self, title, sub, on, command):
        def draw(x, y, w):
            b = self.bottom(self.text(x, y, title, 13.5))  # 説明文(sub)は出さない
            self.toggle(x + w, (y + b) / 2 - 11, on, command)
            return max(b, y + 22)
        return draw

    def label(self, x, y, txt):
        return self.bottom(self.text(x + 2, y, txt, 12.5, self.SUB, True)) + 8

    # ---- 全体
    def draw(self):
        for w in self.widgets:
            w.destroy()
        self.widgets = []
        top = self.body.yview()[0]  # スイッチを押して描き直しても、スクロールの位置はそのまま
        for c in (self.nav, self.body):
            c.delete("all")
            c.config(cursor="")
        self.c = self.nav
        self.draw_nav()
        self.c = self.body
        bw = self.W - self.NAV_W
        getattr(self, "page_" + self.page)(28, self.TOP, bw - 56)
        # 入りきらない分は右側だけスクロールする
        h = max(self.P(self.H), self.body.bbox("all")[3] + self.P(28))
        self.scrolls = h > self.P(self.H)
        self.body.config(scrollregion=(0, 0, self.P(bw), h))
        self.body.yview_moveto(top if self.scrolls else 0)

    def wheel(self, e):
        if not self.scrolls or e.widget not in (self.body, self.nav, self.win):
            return  # 辞書の一覧は一覧のほうでスクロールする
        self.body.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def go(self, page):
        self.page = page
        self.body.yview_moveto(0)
        self.draw()

    def draw_nav(self):
        c = self.c
        # ロゴ: 「○ Exner 日本語入力」の確定版の 1 行組み(tools/make_lockup.py で拡大率ごとに作った画像)。
        # 丸の左端を一覧の文字の左端(24)に、丸の縦の中心を右の見出し(「全般」など)の縦の中心にそろえる
        # (2026-12-23 ユーザー決定「案 1」。前は左端 20・上端 26 で、どちらともそろっていなかった)
        pct = min((100, 125, 150, 175, 200, 250, 300), key=lambda p: abs(p - self.s * 100))
        mid = self.head_mid()
        try:
            img = self.images.get(("lockup", pct)) or tk.PhotoImage(
                file=resource_path("assets", "lockup", f"lockup_{pct}.png"))
            self.images[("lockup", pct)] = img
            c.create_image(self.P(24) - 1, self.P(mid), anchor="w", image=img)  # 画像の縁に 1px の余白がある
        except tk.TclError:
            self.text(24, mid, "Exner", 17, INK, True, anchor="w")
        y = 78
        for key, name in self.PAGES:
            tag = "nav_" + key
            if key == self.page:
                self.rrect(12, y, self.NAV_W - 24, 36, 7, "#ffffff", self.NAV_BG, tags=(tag,))
            self.text(24, y + 18, name, 13, INK, key == self.page,
                      anchor="w", tags=(tag,))
            if key != self.page:
                c.create_rectangle(self.P(12), self.P(y), self.P(self.NAV_W - 12), self.P(y + 36),
                                   fill="", outline="", tags=(tag,))
                self.click(tag, lambda k=key: self.go(k))
            y += 38

    def head_mid(self):
        """右の見出し(上端 TOP)の縦の中心。左上のロゴもこの高さに置く。"""
        return self.TOP + tkfont.Font(root=self.win, font=self.font(21, True)).metrics("linespace") / self.s / 2

    def heading(self, x, y, txt):
        return self.bottom(self.text(x, y, txt, 21, INK, True)) + 14

    def seg_row(self, title, key, options):
        def draw(cx, cy, cw):
            def pick(val):
                self.app.set_setting(key, val)
                self.draw()
            self.text(cx, cy + 14, title, 13.5, anchor="w")
            self.segmented(cx + cw, cy, options, self.app.settings[key], pick)
            return cy + 28
        return draw

    # ---- 全般
    def page_general(self, x, y, w):
        st = self.app.settings
        y = self.heading(x, y, "全般")
        if self.welcome:
            def hello(cx, cy, cw):
                b = self.bottom(self.text(cx, cy, f"{APP_NAME} へようこそ", 13.5, INK, True))
                return self.bottom(self.text(cx, b + 3, "Win＋Space か、タスクバーの入力方式の一覧から「Exner IME」を選ぶと"
                                             "使えます。日本語と英字は 半角/全角・Alt＋`・Ctrl＋Space で切り替えます。",
                                             12, self.SUB, width=cw))
            y = self.card(x, y, w, [hello]) + 12

        def flip(key):
            def f():
                self.app.set_setting(key, not st[key])
                self.draw()
            return f

        def autostart():
            win32.set_autostart(APP_NAME, not win32.autostart_enabled(APP_NAME))
            self.draw()
        y = self.card(x, y, w, [self.srow("日本語入力から始める", "オフなら英字から始まります", st["start_on"], flip("start_on")),
                                self.srow("アプリごとに日本語 / 英字を覚える", "", st["per_app_mode"], flip("per_app_mode")),
                                self.srow("Windows の起動時に開始する", "", win32.autostart_enabled(APP_NAME), autostart)])
        y = self.label(x, y + 14, "AI による変換")

        def model(cx, cy, cw):
            self.text(cx, cy, "モデル", 12.5, self.SUB)
            return self.bottom(self.text(cx + cw, cy, engine_status().replace("モデル: ", ""), 12.5, INK, anchor="ne"))
        y = self.card(x, y, w, [self.srow("AI で変換する", "文脈から同じ読みの言葉を選び分けます。",
                                          st["ai_enabled"], flip("ai_enabled")), model])
        y = self.label(x, y + 14, "入力")

        def kana():
            self.app.set_kana_input(not st["kana_input"])
            self.draw()

        y = self.card(x, y, w, [
            self.srow("ライブ変換", "", st["live_conversion"], flip("live_conversion")),
            self.srow("ライブ変換で長文の先頭を自動確定", "", st["live_auto_commit"], flip("live_auto_commit")),
            self.srow("予測候補（Tab で補完）", "", st["suggest_enabled"], flip("suggest_enabled")),
            self.srow("数式の計算（120*1.1= など）", "", st["calc_enabled"], flip("calc_enabled")),
            self.srow("かな入力", "", st["kana_input"], kana),
            self.seg_row("スペースの幅", "space_mode", SPACE_MODES),
        ])
        y = self.label(x, y + 14, "表示")
        y = self.card(x, y, w, [self.seg_row("候補ウィンドウの大きさ", "candidate_size",
                                             [(k, name) for k, name, _ in CANDIDATE_SIZES])])
        y = self.label(x, y + 14, "学習とプライバシー")

        def learned(cx, cy, cw):
            self.text(cx, cy + 15, "覚えた変換", 13.5, anchor="w")
            self.pill(cx + cw, cy, "消去…", self.clear_learned)
            return cy + 30
        y = self.card(x, y, w, [
            self.srow("シークレットモード（学習を一時停止）", "", st["secret_mode"], flip("secret_mode")),
            learned,
        ])
        y = self.label(x, y + 14, "更新")
        app = self.app

        def status(cx, cy, cw):
            info = getattr(app, "update_info", None)
            msg = getattr(app, "update_state", "") or (f"新しいバージョン {info['version']} があります" if info
                                                       else f"いまのバージョンは {__version__} です")
            self.text(cx, cy + 15, msg, 13.5 if info else 12.5, INK if info else self.SUB, anchor="w", width=cw - 140)
            if info:
                self.pill(cx + cw, cy, "更新する", app.install_update, primary=True)
            else:
                self.pill(cx + cw, cy, "今すぐ確かめる", lambda: app.maybe_check_update(force=True))
            return cy + 30
        y = self.card(x, y, w, [self.srow("更新を自動で確かめる",
                                          "1 日 1 回、新しいバージョンがあるかを確かめます。入力した文章・辞書・設定は送りません。",
                                          st["update_check"], flip("update_check")), status])

    # ---- 入力とキー
    def page_keys(self, x, y, w):
        st = self.app.settings
        y = self.heading(x, y, "入力とキー")

        def flip(key):
            def f():
                self.app.set_setting(key, not st[key])
                self.draw()
            return f

        y = self.label(x, y, "オン / オフの切り替え")
        y = self.card(x, y, w, [
            self.seg_row("Ctrl＋Space", "toggle_ctrl_space", CTRL_SPACE_MODES),
            self.srow("Shift＋CapsLock・英数キーで切り替え", "", st["toggle_shift_caps"], flip("toggle_shift_caps")),
            self.seg_row("変換・無変換", "henkan_muhenkan_mode", HENKAN_MODES),
            self.seg_row("左右 Alt の単押し", "alt_tap_mode", ALT_TAP_MODES),
        ])
        y = self.label(x, y + 14, "キー操作")
        y = self.card(x, y, w, [
            self.seg_row("キー設定", "keymap_preset", KEYMAP_PRESETS),
            self.srow("入力中の Ctrl ショートカット", "", st["ctrl_shortcuts"], flip("ctrl_shortcuts")),
        ])
        y = self.label(x, y + 14, "句読点と記号")
        y = self.card(x, y, w, [
            self.seg_row("句読点", "punct_mode", PUNCT_MODES),
            self.seg_row("中黒・スラッシュ", "slash_mode", SLASH_MODES),
            self.seg_row("括弧", "bracket_mode", BRACKET_MODES),
            self.seg_row("波ダッシュ", "wave_mode", WAVE_MODES),
        ])
        y = self.label(x, y + 14, "文字の幅")
        y = self.card(x, y, w, [
            self.seg_row("英字", "alpha_width", ALPHA_WIDTHS),
            self.seg_row("数字", "digit_width", DIGIT_WIDTHS),
            self.seg_row("記号", "symbol_width", SYMBOL_WIDTHS),
        ])
        y = self.label(x, y + 14, "ローマ字表")

        def romaji_row(cx, cy, cw):
            custom = os.path.exists(ROMAJI_TABLE_PATH)
            self.text(cx, cy + 15, f"ローマ字定義（{'カスタム' if custom else '標準'}）", 13.5, anchor="w")
            rw = self.pill(cx + cw, cy, "読み込み…", self.import_romaji)
            if custom:
                self.pill(cx + cw - rw - 8, cy, "標準に戻す", self.reset_romaji)
            return cy + 30
        self.card(x, y, w, [romaji_row])

    def import_romaji(self):
        path = filedialog.askopenfilename(
            parent=self.win, title="ローマ字表（TSV）を読み込む",
            filetypes=[("ローマ字表 (TSV / TXT)", "*.tsv *.txt"), ("すべてのファイル", "*.*")],
        )
        if not path:
            return
        try:
            n = romaji.import_romaji_table(path)
        except (OSError, ValueError) as e:
            msg = str(e) if isinstance(e, ValueError) else "ファイルを開けませんでした。"
            self.ask("読み込めませんでした", msg, ok="閉じる", cancel=None)
            return
        with self.app.engine.lock:
            if not self.app.engine.composing():
                self.app.engine.reset()
        self.draw()
        self.notify(f"{n} 件のローマ字定義を読み込みました。")

    def reset_romaji(self):
        if not self.ask("標準のローマ字表に戻しますか？", ok="戻す"):
            return
        romaji.reset_romaji_table()
        with self.app.engine.lock:
            if not self.app.engine.composing():
                self.app.engine.reset()
        self.draw()
        self.notify("標準のローマ字表に戻しました。")

    def clear_learned(self):
        if self.ask("覚えた変換をすべて消去しますか？", "消すと元に戻せません。", ok="消去する"):
            self.app.engine.clear_learned()

    # ---- 確認とお知らせ(Windows 標準のダイアログの代わり)
    # 2026-12-23 ユーザー決定「案 a」: 確認は設定の窓を暗くして中に白いカード、お知らせは下に黒い帯を出して自動で消す
    def ask(self, title, body="", ok="OK", cancel="やめる"):
        """設定の窓を暗くし、まん中に白い角丸のカードを出して答えを待つ。ok を押せば True。
        cancel=None ならボタンは ok だけ(失敗を知らせるとき)。Enter は ok、Esc は cancel。"""
        win = self.win
        win.update_idletasks()
        shade = tk.Toplevel(win, bg=INK)
        shade.overrideredirect(True)
        shade.attributes("-alpha", 0.28)
        card = tk.Toplevel(win, bg="#ffffff")
        card.overrideredirect(True)
        cv = tk.Canvas(card, bg="#ffffff", highlightthickness=0, bd=0)
        cv.pack()
        answer = []

        def close(v):
            if not answer:
                answer.append(v)
                self.dialog = None
                card.destroy()
                shade.destroy()
        cw, saved = 340, self.c
        self.c = cv  # text・pill は self.c に描く
        try:
            b = self.bottom(self.text(22, 22, title, 15, INK, True, width=cw - 44))
            if body:
                b = self.bottom(self.text(22, b + 6, body, 12.5, INK, width=cw - 44))
            by = b + 20
            pw = self.pill(cw - 22, by, ok, lambda: close(True), primary=True)
            if cancel:
                self.pill(cw - 22 - pw - 8, by, cancel, lambda: close(False))
            ch = by + 30 + 18
        finally:
            self.c = saved
        cv.config(width=self.P(cw), height=self.P(ch))
        self.dialog = (shade, card, self.P(cw), self.P(ch))
        self.place_dialog()
        win32.round_corners(card)
        card.bind("<Return>", lambda e: close(True))
        card.bind("<Escape>", lambda e: close(bool(not cancel)))
        card.protocol("WM_DELETE_WINDOW", lambda: close(False))
        card.lift()
        card.focus_force()
        card.grab_set()
        win.wait_window(card)
        if not answer:  # 設定の窓ごと閉じられた
            self.dialog = None
            if shade.winfo_exists():
                shade.destroy()
        return bool(answer and answer[0])

    def place_dialog(self):
        """暗くする幕を設定の窓の中身に重ね、カードをそのまん中に置く(窓を動かしたら付いていく)。"""
        if not self.dialog:
            return
        shade, card, w, h = self.dialog
        if not (shade.winfo_exists() and card.winfo_exists()):
            return
        win = self.win
        x, y, W, H = win.winfo_rootx(), win.winfo_rooty(), win.winfo_width(), win.winfo_height()
        shade.geometry(f"{W}x{H}+{x}+{y}")
        card.geometry(f"{w}x{h}+{x + (W - w) // 2}+{y + (H - h) // 2}")
        shade.lift()
        card.lift()

    def notify(self, msg):
        """右側の下に黒い帯で短く知らせ、数秒で消す。押しても消える。"""
        if self.toast:
            self.toast.destroy()
        win = self.win
        win.update_idletasks()
        t = tk.Toplevel(win, bg=INK)
        t.overrideredirect(True)
        cv = tk.Canvas(t, bg=INK, highlightthickness=0, bd=0)
        cv.pack()
        d = self.P(14)
        cv.create_image(self.P(16), 0, anchor="w", image=self.image(("ring", INK), d, d,
                                                                   lambda W, H: CandidateWindow.ring(W, H, INK)),
                        tags=("ring",))
        f = self.font(13)
        txt = cv.create_text(self.P(16 + 14 + 10), self.P(11), anchor="nw", fill="#ffffff", font=f,
                             text="\n".join(self.wrap(line, f, self.P(self.W - self.NAV_W - 56 - 56))
                                            for line in msg.split("\n")))
        x0, y0, x1, y1 = cv.bbox(txt)
        w, h = x1 + self.P(16), y1 + self.P(11)
        cv.coords("ring", self.P(16), y0 + tkfont.Font(root=win, font=f).metrics("linespace") / 2)  # 1 行目の高さ
        cv.config(width=w, height=h)
        body_x = win.winfo_rootx() + self.P(self.NAV_W)
        body_w = win.winfo_width() - self.P(self.NAV_W)
        t.geometry(f"{w}x{h}+{body_x + (body_w - w) // 2}+{win.winfo_rooty() + win.winfo_height() - h - self.P(24)}")
        win32.round_corners(t)
        t.lift()
        self.toast = t

        def gone(_=None):
            if t.winfo_exists():
                t.destroy()
            if self.toast is t:
                self.toast = None
        cv.bind("<Button-1>", gone)
        t.after(3500 + 1500 * msg.count("\n"), gone)

    # ---- ユーザー辞書
    def page_dict(self, x, y, w):
        st, words = self.app.settings, self.app.engine.user_words
        self.text(x, y, "ユーザー辞書", 21, INK, True)

        def auto():
            self.app.set_setting("user_words_auto", not st["user_words_auto"])
            self.draw()
        self.text(x + w, y + 14, "自動で登録", 12, self.SUB, anchor="e")
        self.toggle(x + w - 72, y + 3, st["user_words_auto"], auto, bg=self.BG)
        y += 46
        # 追加の欄(読み・語・品詞・追加)
        self.rrect(x, y, w, 42, 8, "#ffffff", self.BG, "#d5d9de")
        entries = []
        add_w = self.pill(x + w - 6, y + 6, "追加", lambda: self.add_word(*entries), primary=True)
        pos_w = self.pill(x + w - 6 - add_w - 6, y + 6, f"{self.dict_pos} ▾", self.pos_menu)
        fields_w = w - add_w - pos_w - 28
        for i, hint in enumerate(("読み（ローマ字でも入力可）", "語")):
            e = tk.Entry(self.c, relief="flat", bd=0, bg="#ffffff", fg=INK, font=self.font(13.5),
                         insertbackground=INK, highlightthickness=0)
            self.placeholder(e, hint)
            self.c.create_window(self.P(x + 14 + i * fields_w / 2), self.P(y + 21), anchor="w", window=e,
                                 width=self.P(fields_w / 2 - 18), height=self.P(26))
            self.widgets.append(e)
            entries.append(e)
        self.c.create_line(self.P(x + 6 + fields_w / 2), self.P(y + 10), self.P(x + 6 + fields_w / 2), self.P(y + 32),
                           fill=self.ROW_LINE)
        self._attach_reading_romaji(entries[0], entries[1])
        entries[1].bind("<Return>", lambda e: self.add_word(*entries))
        if self.prefill_word:
            pw, self.prefill_word = self.prefill_word, ""
            entries[1].delete(0, "end")
            entries[1].config(fg=INK)
            entries[1].insert(0, pw)
            self.win.after(20, entries[0].focus_set)
        y += 54
        # 一覧
        list_h = self.H - y - 66
        self.rrect(x, y, w, list_h, 8, "#ffffff", self.BG, self.CARD_LINE)
        cols = [(12, "読み"), (12 + (w - 24) * 0.29, "語"), (12 + (w - 24) * 0.57, "品詞"), (12 + (w - 24) * 0.76, "登録日")]
        for cx, name in cols:
            self.text(x + cx, y + 9, name, 12, self.SUB)
        lc = tk.Canvas(self.c, bg="#ffffff", highlightthickness=0, bd=0)
        self.c.create_window(self.P(x + 1), self.P(y + 32), anchor="nw", window=lc,
                             width=self.P(w - 2), height=self.P(list_h - 38))
        self.widgets.append(lc)
        rows = sorted(words.items(), key=lambda t: t[2].get("added", ""), reverse=True)
        rh = 36
        for i, (r, wd, v) in enumerate(rows):
            top = i * rh
            key = (r, wd)
            tag = f"row{i}"
            sel = key in self.selected
            lc.create_rectangle(0, self.P(top), self.P(w), self.P(top + rh), fill="#eaf7f2" if sel else "#ffffff",
                                outline="", tags=(tag,))
            lc.create_line(0, self.P(top), self.P(w), self.P(top), fill=self.ROW_LINE)
            pos_label = v.get("pos") or "名詞"
            for (cx, _), val, size, bold in zip(cols, (r, wd, pos_label, v.get("added", "")[5:].replace("-", "/")),
                                                (13.5, 13.5, 11.5, 12), (False, True, False, False)):
                lc.create_text(self.P(cx), self.P(top + rh / 2), text=val, anchor="w", fill=INK, tags=(tag,),
                               font=self.font(size, bold))
            manual = v.get("how") == "manual"
            chip = "手動" if manual else "自動"
            lc.create_text(self.P(w - 26), self.P(top + rh / 2), text=chip, anchor="center", tags=(tag,),
                           fill=INK if manual else "#1f7e62", font=self.font(11.5))
            lc.tag_bind(tag, "<Button-1>", lambda e, k=key: self.pick(k, e))
        if not rows:
            lc.create_text(self.P((w - 2) / 2), self.P(40), text="まだ登録した語はありません", fill=self.SUB,
                           font=self.font(12.5))
        lc.config(scrollregion=(0, 0, self.P(w), self.P(len(rows) * rh)))
        lc.bind("<MouseWheel>", lambda e: lc.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        y += list_h + 12
        n = len(self.selected)
        self.text(x + 2, y + 15, f"{len(rows)} 語" + (f"（{n} 語を選択中）" if n else ""), 12, self.SUB, anchor="w")
        dw = self.pill(x + w, y, "選んだ語を消す", self.remove_words, bg=self.BG)
        self.pill(x + w - dw - 8, y, "読み込み・書き出し", self.dict_menu, bg=self.BG)

    def pos_menu(self):
        m = tk.Menu(self.win, tearoff=0, font=self.font(12.5))
        for pos in dictio.POS_CHOICES:
            m.add_command(label=pos, command=lambda p=pos: self._set_pos(p))
        m.tk_popup(self.win.winfo_pointerx(), self.win.winfo_pointery())

    def _set_pos(self, pos):
        self.dict_pos = pos
        self.draw()

    def dict_menu(self):
        """ほかの IME の辞書の読み込みと、書き出しを選ぶ小さなメニュー(処理は dictio.py)。"""
        m = tk.Menu(self.win, tearoff=0, font=self.font(12.5))
        m.add_command(label="ほかの IME の辞書を読み込む…", command=self.import_words)
        m.add_command(label="テキストファイルに書き出す…", command=self.export_words)
        m.tk_popup(self.win.winfo_pointerx(), self.win.winfo_pointery())

    def import_words(self):
        path = filedialog.askopenfilename(parent=self.win, title="ユーザー辞書を読み込む",
                                          filetypes=[("テキストファイル", "*.txt"), ("すべてのファイル", "*.*")])
        if not path:
            return
        try:
            res = dictio.import_file(path, self.app.engine.user_words)
        except (OSError, dictio.DictFormatError) as e:
            msg = str(e) if isinstance(e, dictio.DictFormatError) else "ファイルを開けませんでした。"
            self.ask("読み込めませんでした", msg, ok="閉じる", cancel=None)
            return
        self.draw()
        self.notify(res.message())

    def export_words(self):
        path = filedialog.asksaveasfilename(parent=self.win, title="ユーザー辞書を書き出す", defaultextension=".txt",
                                            initialfile="Exner ユーザー辞書.txt",
                                            filetypes=[("テキストファイル", "*.txt")])
        if not path:
            return
        try:
            n = dictio.export_file(path, self.app.engine.user_words)
        except OSError:
            self.ask("書き出せませんでした", ok="閉じる", cancel=None)
            return
        self.notify(f"{n} 語を書き出しました。")

    def placeholder(self, e, hint):
        def show(_=None):
            if not e.get():
                e.insert(0, hint)
                e.config(fg="#9aa0a8")

        def hide(_=None):
            if e.cget("fg") == "#9aa0a8":
                e.delete(0, "end")
                e.config(fg=INK)
        e.bind("<FocusIn>", hide)
        e.bind("<FocusOut>", show)
        show()

    def value(self, e):
        return "" if e.cget("fg") == "#9aa0a8" else e.get().strip()

    def pick(self, key, event):
        if event.state & 0x4:  # Ctrl で足していく
            self.selected ^= {key}
        else:
            self.selected = set() if self.selected == {key} else {key}
        self.draw()

    def _flush_reading_entry(self, er):
        if er.cget("fg") == "#9aa0a8":
            return
        cur = er.get()
        if not cur:
            return
        new_text, new_idx = romaji.convert_reading_romaji(cur, cursor=None, flush=True)
        if new_text != cur:
            er.delete(0, "end")
            er.insert(0, new_text)
            er.icursor(min(new_idx, len(new_text)))

    def _attach_reading_romaji(self, er, ew):
        def on_key(event):
            if event.keysym == "Return":
                self._flush_reading_entry(er)
                if not self.value(ew):
                    ew.focus_set()
                else:
                    self.add_word(er, ew)
                return "break"
            if event.keysym == "Tab":
                self._flush_reading_entry(er)
                return None
            if event.state & 0x20004:  # Control または Alt 押下中(Ctrl+V/C/A/Z 等)はそのまま通す
                return None
            ch = event.char
            if len(ch) == 1 and (("a" <= ch.lower() <= "z") or ch == "-"):
                if er.cget("fg") == "#9aa0a8":
                    er.delete(0, "end")
                    er.config(fg=INK)
                if er.selection_present():
                    er.delete("sel.first", "sel.last")
                er.insert("insert", ch)
                new_text, new_idx = romaji.convert_reading_romaji(er.get(), er.index("insert"), flush=False)
                er.delete(0, "end")
                er.insert(0, new_text)
                er.icursor(new_idx)
                return "break"
            return None

        er.bind("<KeyPress>", on_key)
        er.bind("<FocusOut>", lambda e: self._flush_reading_entry(er), add="+")

    def add_word(self, er, ew):
        self._flush_reading_entry(er)
        r, w = self.value(er), self.value(ew)
        if not r or not w:
            return
        r = dictio.to_reading(r)
        if not r:
            self.notify(dictio.BAD_READING)
            return
        self.app.engine.user_words.add(r, w, "manual", n=2, pos=self.dict_pos)  # 手で足した語は初めから先頭に出す
        self.draw()

    def remove_words(self):
        if not self.selected:
            return
        if not self.ask(f"選んだ {len(self.selected)} 語を消しますか？", "消すと元に戻せません。", ok="消す"):
            return
        for r, w in self.selected:
            self.app.engine.user_words.remove(r, w)
        self.selected = set()
        self.draw()

    # ---- Exner について
    def page_about(self, x, y, w):
        y = self.heading(x, y, "Exner について")

        def info(cx, cy, cw):
            b = cy
            for k, v in (("バージョン", f"{APP_NAME} {__version__}"), ("モデル", engine_status().replace("モデル: ", "")),
                         ("制作", "(c) 2026 xoughn")):
                self.text(cx, b, k, 12.5, self.SUB)
                b = self.bottom(self.text(cx + cw, b, v, 12.5, INK, anchor="ne")) + 10
            return b - 10

        def report(cx, cy, cw):
            self.text(cx, cy + 15, "ご意見・不具合の報告", 13.5, anchor="w")
            self.pill(cx + cw, cy, "フォームを開く", feedback.open_feedback)
            return cy + 30
        y = self.card(x, y, w, [info])
        self.card(x, y + 14, w, [report])

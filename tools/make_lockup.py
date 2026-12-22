"""「○ Exner 日本語入力」の 1 行組み(確定版)を、画面の拡大率ごとの PNG にする(設定の窓の左上に使う)。

tkinter では Inter・Noto Sans JP が使えず、組み方(丸の大きさ・間・日本語の大きさと高さ)もそろわないので、
決まった組み方で画像にしておく。透明な地、アルファつき。

組み方(2026-12-19 確定、ロゴの確定版キャンバス「名前ごとの組み方」):
  丸(円 B) = 大文字 E の高さ(0.727em)の 1.88 倍、丸と Exner の間 0.225em、Exner は Inter 700・字間 -0.035em、
  日本語入力 は Noto Sans JP 900・0.84 倍・間 0.12em・0.05em(自分の大きさに対して)上げる。

    python tools/make_lockup.py --inter Inter-Bold.ttf --jp NotoSansJP-Black.ttf
フォントは「Exner」「日本語入力」の字が入っていれば、字を絞ったものでよい。
"""
import argparse
import os

from PIL import Image, ImageDraw, ImageFont

BRAND = ["#90BC3D", "#69C13C", "#40C05B", "#3FBA7C", "#3EB48E", "#3CAE99", "#3AA8A0", "#38A3A7", "#379DAD"]
INK = (0x16, 0x18, 0x1D, 255)
SIZE = 16  # 100% のときの Exner の文字の大きさ(px)。14 は一覧の文字(13)と同じ強さで見出しに見えなかった(2026-12-23 案 1)
SCALES = [100, 125, 150, 175, 200, 250, 300]
SS = 4  # 細かく描いてから縮める


def rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def brand_at(t):
    t = min(1.0, max(0.0, t)) * (len(BRAND) - 1)
    i = min(int(t), len(BRAND) - 2)
    a, b, f = rgb(BRAND[i]), rgb(BRAND[i + 1]), t - i
    return tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3))


def draw(inter, jp, scale):
    fs = SIZE * scale / 100 * SS
    en, ja = ImageFont.truetype(inter, round(fs)), ImageFont.truetype(jp, round(fs * 0.84))
    d = 1.88 * 0.727 * fs  # 丸の直径
    ring_bottom = 0.292 * fs  # 丸の下端は基準線の 0.292em 下(Web の組み方と同じ)
    track = -0.035 * fs
    w_en = sum(en.getlength(c) for c in "Exner") + track * 4
    x_ja = d + 0.225 * fs + w_en + 0.12 * fs
    w = x_ja + ja.getlength("日本語入力")
    top = d - ring_bottom  # 基準線から上の高さ(丸の上端)
    h = d
    W, H = int(w + 2 * SS), int(h + 2 * SS)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    base = SS + top
    # 丸: 外 30、内 20(円 B)のグラデーション
    ring = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    R, r, cx, cy = d / 2, d / 2 * 20 / 30, SS + d / 2, SS + d / 2
    px = ring.load()
    for y in range(int(cy - R) - 1, int(cy + R) + 2):
        for x in range(int(cx - R) - 1, int(cx + R) + 2):
            dist = ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5
            if r <= dist <= R and 0 <= x < W and 0 <= y < H:
                px[x, y] = brand_at(((x - cx + R) + (y - cy + R)) / (2 * d)) + (255,)
    img.alpha_composite(ring)
    g = ImageDraw.Draw(img)
    x = SS + d + 0.225 * fs
    for c in "Exner":
        g.text((x, base), c, font=en, fill=INK, anchor="ls")
        x += en.getlength(c) + track
    g.text((SS + x_ja, base - 0.05 * fs * 0.84), "日本語入力", font=ja, fill=INK, anchor="ls")
    return img.resize((max(1, round(W / SS)), max(1, round(H / SS))), Image.LANCZOS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inter", required=True)
    ap.add_argument("--jp", required=True)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "assets", "lockup"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for s in SCALES:
        im = draw(a.inter, a.jp, s)
        im.save(os.path.join(a.out, f"lockup_{s}.png"))
        print(s, im.size)


if __name__ == "__main__":
    main()

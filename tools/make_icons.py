"""assets/ のアイコンを作る(Pillow が必要。生成物はリポジトリに入れてあるので、作り直すときだけ使う)。

ロゴの確定版(アプリ形 A)に合わせる。
  app.ico・app.png  ロゴのグラデーションの角丸(角は一辺の 23%)に白い輪(64 格子で外の半径 21・内 14)
  tray_on.ico       灰色の角丸に白い「あ」(日本語入力のとき。タスクバーの入力の表示)
  tray_off.ico      灰色の角丸に白い「A」(英字のとき)
文字の書体は既定で Yu Gothic Bold(Windows)。別の書体は --font で渡す(1.0.0 の同梱物は Noto Sans JP Black で作った)。
"""
import argparse
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets")
FONT = r"C:\Windows\Fonts\YuGothB.ttc"
# ロゴのグラデーション(OKLCH の規則で導いた萌黄→青竹→浅葱、9 色、135°)
BRAND = ["#90BC3D", "#69C13C", "#40C05B", "#3FBA7C", "#3EB48E", "#3CAE99", "#3AA8A0", "#38A3A7", "#379DAD"]
GREY = (0x5B, 0x61, 0x6B)
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
SS = 8  # 大きく描いてから縮める(輪郭をなめらかに)


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def gradient(size):
    """135° のグラデーション(左上が萌黄、右下が浅葱)。なめらかなので小さく作って広げる。"""
    s = min(size, 256)
    stops = [_rgb(c) for c in BRAND]
    line = []
    for i in range(2 * s - 1):
        t = i / (2 * s - 2) * (len(stops) - 1)
        k = min(int(t), len(stops) - 2)
        f = t - k
        line.append(tuple(round(stops[k][j] + (stops[k + 1][j] - stops[k][j]) * f) for j in range(3)))
    img = Image.new("RGB", (s, s))
    px = img.load()
    for y in range(s):
        for x in range(s):
            px[x, y] = line[x + y]
    return img.resize((size, size), Image.BICUBIC)


def tile(size, fill, mark):
    s = size * SS
    bg = gradient(s) if fill == "brand" else Image.new("RGB", (s, s), fill)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=round(s * 0.23), fill=255)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    img.paste(bg, (0, 0), mask)
    mark(ImageDraw.Draw(img), s)
    return img.resize((size, size), Image.LANCZOS)


def ring(d, s):
    """白い輪(中はグラデーションのまま見える)。"""
    c, ro, ri = s / 2, s * 21 / 64, s * 14 / 64
    d.ellipse([c - ro, c - ro, c + ro, c + ro], outline=(255, 255, 255, 255), width=round(ro - ri))


def glyph(char, font_path):
    def draw(d, s):
        font = ImageFont.truetype(font_path, round(s * 15 / 24))  # 「あ」「A」の表示(24 角に 15)と同じ割合
        box = d.textbbox((0, 0), char, font=font)
        w, h = box[2] - box[0], box[3] - box[1]
        d.text(((s - w) / 2 - box[0], (s - h) / 2 - box[1]), char, font=font, fill=(255, 255, 255, 255))
    return draw


def save(name, fill, mark):
    images = [tile(n, fill, mark) for n in SIZES]
    images[-1].save(os.path.join(OUT, name), sizes=[(n, n) for n in SIZES], append_images=images[:-1])
    return images[-1]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", default=FONT, help="「あ」「A」の書体")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    save("app.ico", "brand", ring).save(os.path.join(OUT, "app.png"))
    save("tray_on.ico", GREY, glyph("あ", args.font))  # 2026-12-20 ユーザー: 「あ」も緑はやりすぎ、A と同じ灰色に
    save("tray_off.ico", GREY, glyph("A", args.font))
    print("icons written to", OUT)

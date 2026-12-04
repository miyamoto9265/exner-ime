"""assets/ のアイコンを作る(Pillow が必要。生成物はリポジトリに入れてあるので、作り直すときだけ使う)。"""
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets")
FONT = r"C:\Windows\Fonts\YuGothB.ttc"
ACCENT, GREY = (47, 111, 221, 255), (110, 110, 110, 255)
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def tile(size, char, bg, scale=0.62):
    s = size * 4  # 大きく描いてから縮める(輪郭をなめらかに)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.22), fill=bg)
    font = ImageFont.truetype(FONT, int(s * scale))
    box = d.textbbox((0, 0), char, font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text(((s - w) / 2 - box[0], (s - h) / 2 - box[1]), char, font=font, fill=(255, 255, 255, 255))
    return img.resize((size, size), Image.LANCZOS)


def save(name, char, bg):
    images = [tile(n, char, bg) for n in SIZES]
    images[-1].save(os.path.join(OUT, name), sizes=[(n, n) for n in SIZES], append_images=images[:-1])


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    save("app.ico", "E", ACCENT)  # Exner の E
    save("tray_on.ico", "あ", ACCENT)
    save("tray_off.ico", "A", GREY)
    tile(256, "E", ACCENT).save(os.path.join(OUT, "app.png"))
    print("icons written to", OUT)

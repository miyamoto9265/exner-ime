"""macOS の入力メニュー用のアイコンを作る(Pillow が必要。生成物は assets/macos/ に入れてあるので、作り直すときだけ使う)。

  menu.png・menu@2x.png  メニューバーの入力メニュー(16pt)。黒の輪だけのテンプレート画像
                         (TISIconIsTemplate で macOS が明暗に合わせて色を付ける)。円だけの形 B(外の半径 30・内 20、64 格子)を 16pt いっぱいに
  list.png・list@2x.png  システム設定の入力ソースの一覧(16pt)。アプリ形 A(グラデの角丸に白い輪)
build_pkg.sh が tiffutil で 1x と 2x を 1 つの .tiff にまとめる。
"""
import os

from PIL import Image, ImageDraw

from make_icons import tile, ring

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "macos")
SS = 8


def menu(size):
    s = size * SS
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    c = s / 2
    ro = s * 0.47
    ri = ro * 20 / 30
    ImageDraw.Draw(img).ellipse([c - ro, c - ro, c + ro, c + ro], outline=(0, 0, 0, 255), width=round(ro - ri))
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for name, scale in (("", 1), ("@2x", 2)):
        menu(16 * scale).save(os.path.join(OUT, f"menu{name}.png"))
        tile(16 * scale, "brand", ring).save(os.path.join(OUT, f"list{name}.png"))
    print("icons written to", OUT)

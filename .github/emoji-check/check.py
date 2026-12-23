"""一時的な確認: Windows でカラー絵文字が描けるか(マージ前に消す)。"""
import base64, os, sys, types, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))
try:
    import MeCab  # noqa
except Exception:
    sys.modules["MeCab"] = types.ModuleType("MeCab")
from exner import color_emoji
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
from PIL import Image, ImageGrab
for i, t in enumerate(["😀", "🍣", "☀️", "👍🏽", "🇯🇵", "👨‍👩‍👧", "❤", "★"]):
    r = color_emoji.render(t, 26)
    print(t.encode("unicode_escape"), None if r is None else r[:2])
    if r:
        p = os.path.join(out, f"e{i}.png")
        open(p, "wb").write(base64.b64decode(r[2]))
        im = Image.open(p).convert("RGBA")
        sat = sum(1 for (R, G, B, A) in im.getdata() if A > 128 and max(R, G, B) - min(R, G, B) > 60)
        print("  colored px", sat, "of", im.size[0] * im.size[1])
import tkinter as tk
from exner import ui
root = tk.Tk(); root.withdraw()
w = ui.CandidateWindow(root)
view = {"rect": (200, 200, 260, 230), "segs": [], "page": "1/3",
        "cands": [(1, "😀", True, False, ""), (2, "🍣", False, True, ""), (3, "笑顔", False, False, ""),
                  (4, "👨‍👩‍👧", False, False, ""), (5, "★", False, False, "")]}
w.render(view)
for _ in range(20):
    root.update(); time.sleep(0.05)
x, y = w.win.winfo_rootx(), w.win.winfo_rooty()
ww, hh = w.win.winfo_width(), w.win.winfo_height()
print("window", x, y, ww, hh)
ImageGrab.grab((x - 10, y - 10, x + ww + 10, y + hh + 10)).save(os.path.join(out, "candwin.png"))

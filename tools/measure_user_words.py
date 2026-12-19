"""登録した語を Werni の網に足したときの点数を測る(自動ユーザー辞書登録で AI に採点させる案の下調べ)。

    python tools/measure_user_words.py [--bonus 0 1 2 3]

文ごとに、文節の区切りと、登録した語を含む文節の上位の候補と確率を出す。「狙った文」では登録した語が上に、
「狙っていない文」では下に来てほしい。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import werni  # noqa: E402
from exner.converter import Converter  # noqa: E402

WORDS = [("たいし", "胎脂"), ("しよう", "視葉"), ("だいいっこう", "第一稿"), ("しょうのうかく", "小脳核"),
         ("むらたけん", "村田研")]
# (文脈, 読み, 狙った語 か None)
CASES = [
    ("新生児の皮膚は", "たいしでおおわれている", "胎脂"),
    ("生まれたばかりの赤ちゃんの", "たいしをふきとる", "胎脂"),
    ("", "たいしがのこっている", "胎脂"),
    ("", "それにたいして", None),
    ("", "たいしかんにいく", None),
    ("", "たいしがきこくした", None),
    ("昆虫の脳では", "しようからのにゅうりょく", "視葉"),
    ("ハエの", "しようのこうぞう", "視葉"),
    ("", "すうじゅっけんにしようか", None),
    ("", "じどうゆーざーじしょとうろくにしよう", None),
    ("", "このきのうをしようする", None),
    ("", "しようしょをよむ", None),
    ("論文の", "だいいっこうをかいた", "第一稿"),
    ("", "だいいっこうがおわった", "第一稿"),
    ("", "しょうのうかくのしんけいさいぼう", "小脳核"),
    ("", "むらたけんのみなさん", "村田研"),
]


def show(model, mozc, ctx, reading, target, extra, bonus):
    segs, probs = model.convert(mozc, ctx, [reading], True, extra, bonus)
    best = "".join(max(p, key=p.get) if p else c[0] for (_, c), p in zip(segs, probs))
    parts = []
    for (r, cands), p in zip(segs, probs):
        if p and any(w in c for _, w in extra for c in p):
            top = sorted(p.items(), key=lambda kv: -kv[1])[:4]
            parts.append(f"[{r}] " + " ".join(f"{c}:{v:.2f}" for c, v in top))
    hit = "-" if target is None else ("○" if target in best else "×")
    wrong = target is None and any(w in best for _, w in extra)
    print(f"  {hit}{'!' if wrong else ' '} {best}   " + " / ".join(parts))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bonus", type=float, nargs="*", default=[0.0, 1.0, 2.0, 3.0])
    a = ap.parse_args()
    model = werni.load("cpu")
    if not model:
        sys.exit("Werni が見つかりません")
    mozc = Converter()
    print("登録なし")
    for ctx, reading, target in CASES:
        show(model, mozc, ctx, reading, target, (), 0.0)
    for b in a.bonus:
        print(f"登録あり bonus={b}")
        for ctx, reading, target in CASES:
            show(model, mozc, ctx, reading, target, tuple(WORDS), b)


if __name__ == "__main__":
    main()

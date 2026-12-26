"""記号・絵文字・顔文字・単漢字の候補の辞書 (assets/symbols.json) を、Mozc のデータから作る。

使うのは Mozc (https://github.com/google/mozc, BSD 3-Clause License, Copyright 2010-2018 Google Inc.) の
  src/data/symbol/symbol.tsv          記号 (説明つき)
  src/data/emoji/emoji_data.tsv       絵文字 (Unicode の絵文字のデータから Mozc が作ったもの)
  src/data/emoticon/emoticon.tsv      顔文字
  src/data/single_kanji/single_kanji.tsv  単漢字
Mozc の LICENSE で別のライセンスが付いているのは src/data/dictionary* (IPAdic など) だけで、これらは BSD 3-Clause。

  python tools/make_symbols.py               # MOZC_COMMIT のものを GitHub から取ってくる
  python tools/make_symbols.py --src <dir>   # 手元に置いたファイルから作る

並び順は Mozc のファイルの順 (よく使うものが先) を基本にして、PREFER に書いたものを前に出す。
全角の英数記号 (（ など) には半角 (( など) を、半角には全角を続けて足し、説明の頭に [全]・[半] を付ける。
"""
import argparse
import json
import os
import re
import urllib.request

MOZC_COMMIT = "26a0f5ee9fafebf8524598194390d5510a51000c"
FILES = {
    "symbol": "src/data/symbol/symbol.tsv",
    "emoji": "src/data/emoji/emoji_data.tsv",
    "emoticon": "src/data/emoticon/emoticon.tsv",
    "kanji": "src/data/single_kanji/single_kanji.tsv",
    "variant": "src/data/single_kanji/variant_rule.txt",
}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "symbols.json")

# 前に出す記号 (読み → この順で先頭に)。Mozc の順では「ひだり」の 1 番目が ◁ になるなど、
# よく使うものが後ろにあるときに足す
PREFER = {
    "ひだり": "←", "みぎ": "→", "うえ": "↑", "した": "↓",
    "やじるし": "←↑→↓⇒⇔", "ならば": "⇒", "どうち": "⇔",
    "かっこ": ["（）", "「」", "【】", "『』", "〈〉"],
    "から": "～〜", "なみ": "～〜", "にょろ": "～〜", "ちるだ": "～~", "~": "～〜",
    "まる": "○●◎", "さんかく": "△▲▽▼", "しかく": "□■◇◆", "ほし": "☆★", "ばつ": "×",
    "こめ": "※", "ころん": "：", "せみころん": "；",
    "あるふぁ": "α", "べーた": "β", "がんま": "γ", "でるた": "δ", "しーた": "θ", "らむだ": "λ", "みゅー": "μ",
    "ぱい": "π", "しぐま": "σ", "ふぁい": "φ", "おめが": "ω",
    "えん": "￥", "ど": "°℃",
}
# 前に出す絵文字
PREFER_EMOJI = {
    "はーと": "❤️", "ねこ": "🐱🐈", "いぬ": "🐶🐕", "えがお": "😊😄", "わらい": "😂🤣", "ほし": "⭐🌟",
    "きらきら": "✨", "はな": "🌸", "さくら": "🌸", "ひ": "🔥", "ほのお": "🔥", "て": "👍👋🙏",
    "ぐっど": "👍", "おめでとう": "🎉🎊", "くらっかー": "🎉",
}
# 説明にこれを含む記号は、明示して打ったとき (読みがそのものの名前のとき) 以外は後ろに回す (Mozc と同じ考え)
RARE = ("ヒエログリフ", "変体仮名", "濁点付き仮名", "鼻濁音", "アイヌ語カナ", "発音記号")

FULL = {chr(c): chr(c + 0xFEE0) for c in range(0x21, 0x7F)}
FULL["~"] = "～"
HALF = {v: k for k, v in FULL.items()}


def fetch(src, name):
    if src:
        return open(os.path.join(src, os.path.basename(FILES[name])), encoding="utf-8").read()
    url = f"https://raw.githubusercontent.com/google/mozc/{MOZC_COMMIT}/{FILES[name]}"
    with urllib.request.urlopen(url) as r:
        return r.read().decode("utf-8")


def width_variants(text, desc):
    """[(表記, 説明)]。全角の英数記号を含むものは半角を、半角のものは全角を続ける。"""
    if any(c in HALF for c in text):
        half = "".join(HALF.get(c, c) for c in text)
        return [(text, f"[全] {desc}".strip()), (half, f"[半] {desc}".strip())]
    if any(c in FULL for c in text) and all(c in FULL or not c.isascii() for c in text):
        full = "".join(FULL.get(c, c) for c in text)
        return [(text, f"[半] {desc}".strip()), (full, f"[全] {desc}".strip())]
    return [(text, desc)]


def add(table, reading, text, desc):
    lst = table.setdefault(reading, [])
    if all(t != text for t, _ in lst):
        lst.append((text, desc))


def prefer(lst, front):
    """front の表記を、その順で先頭に出す (絵文字の異体字セレクタ U+FE0F の有無は見ない)。"""
    front = list(front) if isinstance(front, str) else front
    rank = {t.replace("️", ""): i for i, t in enumerate(front)}
    return sorted(lst, key=lambda td: rank.get(td[0].replace("️", ""), len(rank)))


def symbols(text):
    table, rare = {}, {}
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) < 4 or f[0] == "POS" or not f[1]:
            continue
        desc = f[3] + (f"({f[4]})" if len(f) > 4 and f[4] else "")
        for reading in f[2].split():
            reading = "".join(HALF.get(c, c) for c in reading).lower()
            is_rare = any(r in desc for r in RARE) and reading not in ("ひえろぐりふ", "へんたいがな")
            add(rare if is_rare else table, reading, f[1], desc)
    # 波ダッシュ (〜 U+301C) には、Windows でよく使う全角チルダ (～ U+FF5E) を並べる
    for lst in table.values():
        for i, (t, d) in enumerate(lst):
            if t == "〜" and all(x != "～" for x, _ in lst):
                lst.insert(i, ("～", "チルダ"))
                break
    for reading in ("~", "ちるだ"):
        lst = [td for td in table.setdefault(reading, []) if td[0] not in ("～", "~")]
        table[reading] = [("～", "チルダ"), ("~", "チルダ")] + lst
    out, promote = {}, {}
    for reading, lst in table.items():
        if reading in PREFER:
            # 括弧の組 (「（）」) のように PREFER にない表記もあるので、足してから並べる
            for t in (PREFER[reading] if not isinstance(PREFER[reading], str) else list(PREFER[reading])):
                if all(x != t for x, _ in lst):
                    lst.append((t, ""))
            lst = prefer(lst, PREFER[reading])
        out[reading] = [list(v) for t, d in lst for v in width_variants(t, d)]
        if reading in PREFER:  # 前に出すのは PREFER に書いたもの(と、その半角・全角)だけ
            front = set(PREFER[reading])
            k = 0
            while k < len(out[reading]) and (out[reading][k][0] in front or
                                              "".join(FULL.get(c, c) for c in out[reading][k][0]) in front):
                k += 1
            promote[reading] = k
    for reading in out:
        seen, uniq = set(), []
        for t, d in out[reading]:
            if t not in seen:
                seen.add(t)
                uniq.append([t, d])
        out[reading] = uniq
    return out, {r: [list(v) for v in lst] for r, lst in rare.items()}, promote


def emoji_version(v):
    m = re.match(r"E(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else (99, 0)


def to_katakana(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def emoji(text):
    table = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        f = line.split("\t")
        if len(f) < 7 or not f[1]:
            continue
        name = f[4] if f[4] and f[4] not in ("絵文字",) else ""
        desc = f"絵文字 {name}".strip() if name and name != "顔" else "絵文字"
        version = emoji_version(f[6])
        zwj = "‍" in f[1]
        for i, reading in enumerate(f[2].split()):
            if not re.fullmatch(r"[ぁ-ゖー]+", reading):
                continue  # 「#」「1」などの読みは数字・記号の候補と重なるので使わない
            match = name in (reading, to_katakana(reading))
            table.setdefault(reading, []).append(((zwj, not match, version), f[1], desc))
    out = {}
    for reading, lst in table.items():
        lst.sort(key=lambda x: x[0])  # 合成した絵文字は後ろ、読みと名前が同じもの・古くからあるものを前に
        pairs = [(t, d) for _, t, d in lst]
        if reading in PREFER_EMOJI:
            pairs = prefer(pairs, split_emoji(PREFER_EMOJI[reading]))
        out[reading] = [list(p) for p in pairs]
    return out


def split_emoji(s):
    """絵文字の並びを 1 つずつに (異体字セレクタ U+FE0F は前の字に付ける)。"""
    out = []
    for c in s:
        if c in "️‍" and out:
            out[-1] += c
        else:
            out.append(c)
    return out


def emoticons(text):
    table = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        f = line.split("\t")
        if len(f) < 2 or not f[0]:
            continue
        for reading in f[1].split() + ["かおもじ"]:
            lst = table.setdefault(reading, [])
            if f[0] not in lst:
                lst.append(f[0])
    return table


def kanji(text):
    out = {}
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) == 2 and f[0] and not f[0].startswith("#"):
            out[f[0]] = f[1]
    return out


def variants(text):
    """Mozc の variant_rule.txt から {対象字: '<標準字>の<種別>'} を作る。"""
    out = {}
    kind = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" not in line:
            kind = line
            continue
        target, orig = line.split("\t", 1)[:2]
        if target and orig and kind and target not in out:
            out[target] = f"{orig}の{kind}"
    # 字形が紛らわしい記号の Unicode 区別
    for ch, note in (("〜", "波ダッシュ (U+301C)"), ("～", "全角チルダ (U+FF5E)"),
                     ("−", "マイナス (U+2212)"), ("－", "全角ハイフン (U+FF0D)")):
        out.setdefault(ch, note)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", help="Mozc の tsv を置いたフォルダー (無ければ GitHub から取る)")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    sym, rare, promote = symbols(fetch(args.src, "symbol"))
    data = {
        "source": f"Mozc {MOZC_COMMIT} (BSD 3-Clause License, Copyright 2010-2018 Google Inc.)",
        "symbols": sym, "promote": promote, "rare": rare, "emoji": emoji(fetch(args.src, "emoji")),
        "emoticons": emoticons(fetch(args.src, "emoticon")), "kanji": kanji(fetch(args.src, "kanji")),
        "variants": variants(fetch(args.src, "variant")),
    }
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print(args.out, os.path.getsize(args.out) // 1024, "KB",
          {k: len(v) for k, v in data.items() if isinstance(v, dict)})


if __name__ == "__main__":
    main()

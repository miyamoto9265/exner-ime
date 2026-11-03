"""MCK-Bench の下書きに、読みの下書きを付ける(人手確認の前の下調べ)。

読みは UniDic(unidic-lite)の書字形の読み。読みの無い文字(英字・数字・記号)はそのまま残し、
needs_check を立てる。許容解は元の文だけを入れておき、表記ゆれは人手確認で足す。

使い方: python tools/mck/annotate.py <drafts.jsonl> [--out items.jsonl]
Mozc(mozcpy。Mozc の辞書を MeCab で引く簡易版で、Exner の土台と同じ)の上位3つも付ける。
mozc_top1_correct は「Mozc なら一発で正しく変換できる文」の印で、難しさの目安と配分の調整に使う。

出力(1行1文): 下書きの欄 + {"reading", "answers": [text], "mozc": [上位3つ], "mozc_top1_correct",
                              "needs_check", "status": "draft"}
"""
import argparse
import json
import os
import random
import re

import MeCab
import unidic_lite

KANA_FIELD = 17  # tools/make_homophone_data.py と同じ
KANA = re.compile(r"^[ぁ-ゖァ-ヺー]+$")
OVERRIDE = {"私": "わたし"}  # UniDic は「わたくし」と読むが、ふだんの入力は「わたし」


def to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


class Reader:
    def __init__(self):
        self.tagger = MeCab.Tagger("-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r " + os.devnull)

    def read(self, text):
        """(読み, 確認が要るか)"""
        out, check = [], False
        node = self.tagger.parseToNode(text)
        while node:
            s = node.surface
            if s:
                f = node.feature.split(",")
                kana = f[KANA_FIELD] if len(f) > KANA_FIELD else "*"
                if s in OVERRIDE:
                    out.append(OVERRIDE[s])
                elif KANA.match(s):
                    out.append(to_hiragana(s))  # かなは書いたまま(「は」「へ」も入力どおり)
                elif kana not in ("", "*") and KANA.match(kana):
                    out.append(to_hiragana(kana))
                else:
                    out.append(s)
                    if not re.match(r"^[、。！？!?「」『』（）()・…ー〜\s]+$", s):
                        check = True
            node = node.next
        return "".join(out), check


PUNCT = "、。！？"
INDEP = {"名詞", "代名詞", "動詞", "形容詞", "形状詞", "副詞", "連体詞", "接続詞", "感動詞", "接頭辞"}
CUT_MODES = (("one", 3), ("few", 4), ("clause", 3))  # 1文節 / 2〜3文節 / 句読点まで、の重み


def bunsetsu(tagger, text):
    """文を文節(自立語+付属語)に切る。粗い規則: 自立語で新しい文節を始める。ただし
    接頭辞の直後、名詞の連続(複合語)、助詞「て」などの直後の非自立動詞、記号は前につなぐ。"""
    out, prev = [], None
    node = tagger.parseToNode(text)
    while node:
        s = node.surface
        if s:
            f = node.feature.split(",")
            pos, pos2 = f[0], f[1] if len(f) > 1 else ""
            new = pos in INDEP
            if prev:
                ppos, ppos2, psurf = prev
                if ppos == "接頭辞" or pos in ("補助記号", "記号") or pos2 == "接尾辞":
                    new = False
                elif pos in ("名詞", "代名詞", "形状詞") and ppos in ("名詞", "形状詞") and ppos2 != "助動詞語幹":
                    new = False  # 複合名詞
                elif pos == "動詞" and pos2 == "非自立可能" and ppos == "助詞" and psurf in ("て", "で"):
                    new = False  # 〜している、〜してみる
                elif pos == "動詞" and ppos == "名詞" and ("サ変" in ppos2 or pos2 == "非自立可能"):
                    new = False  # 転倒する、記載願います、義務付ける
                elif pos == "形容詞" and pos2 == "非自立可能" and ppos == "名詞":
                    new = False  # 気持ちよい
            if new or not out:
                out.append(s)
            else:
                out[-1] += s
            prev = (pos, pos2, s)
        node = node.next
    return out


def cut_target(tagger, text, word, rng):
    """種の語を含む入力単位を選ぶ。(前の部分, 対象文, 記録) を返す。
    長さは問題ごとに変え、どう切ったかは記録に残す(後から切り直せる)。"""
    bs = bunsetsu(tagger, text)
    pos, k = 0, None
    for i, b in enumerate(bs):
        if word in b or (word in text[pos:pos + len(b)]):
            k = i
            break
        pos += len(b)
    if k is None:  # 語が文節をまたぐ
        i = text.find(word)
        if i < 0:
            return None
        acc = 0
        for j, b in enumerate(bs):
            if acc <= i < acc + len(b):
                k = j
                break
            acc += len(b)
        if k is None:
            return None
    mode = rng.choices([m for m, _ in CUT_MODES], [w for _, w in CUT_MODES])[0]
    st = k
    if mode == "one":
        en = k + 1
    elif mode == "few":
        n = rng.choice((2, 3))
        st = max(0, k - rng.randint(0, n - 1))
        en = min(len(bs), st + n)
    else:  # 句読点まで
        st, en = k, k + 1
        while st > 0 and not bs[st - 1].rstrip()[-1:] in PUNCT:
            st -= 1
        while en < len(bs) and not bs[en - 1].rstrip()[-1:] in PUNCT:
            en += 1
    # 対象の直前が読点なら、それより前には広げない(句読点までの単位の外に出ない)
    while st < k and any(p in bs[st] for p in PUNCT) and bs[st].rstrip()[-1:] in PUNCT:
        st += 1
    return "".join(bs[:st]), "".join(bs[st:en]), {"mode": mode, "bunsetsu": bs, "start": st, "end": en}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("drafts")
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-chunk", action="store_true", help="文全体を対象文にする(区切らない)")
    ap.add_argument("--cut-seed", type=int, default=0, help="切る長さを選ぶ乱数の種(項目 id と合わせて決める)")
    args = ap.parse_args()
    r = Reader()
    try:
        import mozcpy
        mozc = mozcpy.Converter()
    except ImportError:
        mozc = None
        print("mozcpy が無いので Mozc の印は付けません")
    out = open(args.out or args.drafts.replace("drafts", "items"), "w", encoding="utf-8")
    with open(args.drafts, encoding="utf-8") as f:
        items = [json.loads(line) for line in f]
    items = [d for d in items if d.get("text")]
    for d in items:
        cut = None
        if not args.no_chunk and d.get("seed_word"):
            rng = random.Random(f"{args.cut_seed}:{d.get('id')}")
            cut = cut_target(r.tagger, d["text"], d["seed_word"], rng)
        if cut:
            d["full_text"] = d["text"]
            d["context"] = (d.get("context") or "") + cut[0]
            d["text"] = cut[1]
            d["cut"] = dict(cut[2], seed=args.cut_seed)
        reading, check = r.read(d["text"])
        d.update(reading=reading, answers=[d["text"]], needs_check=check, status="draft", notes=[])
        if mozc:
            d["mozc"] = mozc.convert(reading, n_best=3)
            d["mozc_top1_correct"] = bool(d["mozc"]) and d["mozc"][0] in d["answers"]
    # 文脈の対は、両方の読みが同じでなければ問題にならない
    pairs = {}
    for d in items:
        if d.get("pair_id"):
            pairs.setdefault(d["pair_id"], []).append(d)
    for ds in pairs.values():
        if len(ds) != 2 or ds[0]["reading"] != ds[1]["reading"]:
            for d in ds:
                d["needs_check"] = True
                d["notes"].append("対の読みが一致しない")
    for d in items:
        out.write(json.dumps(d, ensure_ascii=False) + "\n")
    print(len(items), "文")


if __name__ == "__main__":
    main()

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


def chunk_around(text, word):
    """種の語を含む、読点・句点で区切ったひと区切りと、その前の部分を返す。
    実際の入力は読点くらいで区切って変換するので、そこまでを1問にする(前の部分は文脈に回す)。"""
    i = text.find(word)
    if i < 0:
        return None
    st = max(text.rfind(p, 0, i) for p in PUNCT) + 1
    rest = text[i + len(word):]
    ends = [rest.find(p) for p in PUNCT if rest.find(p) >= 0]
    en = i + len(word) + (min(ends) + 1 if ends else len(rest))
    return text[:st], text[st:en]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("drafts")
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-chunk", action="store_true", help="文全体を対象文にする(区切らない)")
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
        cut = None if args.no_chunk or not d.get("seed_word") else chunk_around(d["text"], d["seed_word"])
        if cut and cut[1] != d["text"]:
            d["full_text"] = d["text"]
            d["context"] = (d.get("context") or "") + cut[0]
            d["text"] = cut[1]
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

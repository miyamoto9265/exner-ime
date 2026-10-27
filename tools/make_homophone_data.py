"""日本語の文章から、かな漢字変換の学習・評価データを作る。

文を UniDic で読みに直し、その読みを IME と同じ方法(Converter.segment)で文節に分ける。
文節ごとに Mozc の候補を付け、元の文の表記を正解にする。
文書ごとに test(5%)・dev(5%)・train(残り)に分けるので、同じ文書が二つに入ることはない。

使い方: python tools/make_homophone_data.py [--sentences 20000] [--out data/homophones] [parquet ...]
  parquet を省くと、HF のキャッシュにある CulturaX の日本語を使う。
  必要: requirements-dev.txt (unidic-lite、pyarrow)
出力(1行1文): {"doc", "context": 前の文(最大 200 字), "segments": [{"reading", "surface", "cands", "scored"}]}
  scored: 手元のモデルが採点する候補の数(上から)
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sys

import MeCab
import pyarrow.parquet as pq
import unidic_lite

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner.converter import Converter  # noqa: E402

CULTURAX = os.path.expanduser("~/.cache/huggingface/hub/datasets--uonlp--CulturaX/snapshots/*/ja/*.parquet")
KANA_FIELD = 17  # UniDic の書字形の読み(「は」→ハ、「行っ」→イッ)
SENTENCE = re.compile(r"[^。！？\n]+[。！？]")
ALLOWED = re.compile(r"^[ぁ-ゖァ-ヺー一-龯々〆ヶ、。！？]+$")  # 英数字や記号の多い文は IME の入力とずれるので外す
PUNCT = set("、。！？")


def to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


class Builder:
    def __init__(self):
        self.tagger = MeCab.Tagger("-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r nul")
        self.tagger.parse("")
        self.conv = Converter()
        self.cands = {}

    def tokens(self, sentence):
        """[(表記, 読み)]。読みの分からない語があれば None。"""
        out = []
        node = self.tagger.parseToNode(sentence)
        while node:
            if node.surface:
                f = node.feature.split(",")
                if node.surface in PUNCT:
                    out.append((node.surface, node.surface))
                elif len(f) > KANA_FIELD and f[KANA_FIELD] not in ("", "*"):
                    out.append((node.surface, to_hiragana(f[KANA_FIELD])))
                else:
                    return None
            node = node.next
        return out

    def segments(self, sentence):
        """IME と同じ区切りの文節。区切りが語の途中に入るときは None。"""
        toks = self.tokens(sentence)
        if not toks:
            return None
        readings = self.conv.segment("".join(r for _, r in toks))
        segs, i = [], 0
        for reading in readings:
            surface, got = "", ""
            while len(got) < len(reading) and i < len(toks):
                surface += toks[i][0]
                got += toks[i][1]
                i += 1
            if got != reading:
                return None
            if reading not in self.cands:
                if len(self.cands) > 200_000:
                    self.cands.clear()
                self.cands[reading] = self.conv.candidates(reading)
            cands = self.cands[reading]
            segs.append({"reading": reading, "surface": surface, "cands": cands, "scored": cands.scored})
        return segs if i == len(toks) else None


def split_of(doc):
    h = int(hashlib.md5(doc.encode()).hexdigest()[:8], 16) % 100
    return "test" if h < 5 else "dev" if h < 10 else "train"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("parquet", nargs="*")
    ap.add_argument("--sentences", type=int, default=20000, help="作る文の数(3つの分け方の合計)")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "homophones"))
    ap.add_argument("--per-doc", type=int, default=5, help="1文書から取る文の数の上限")
    args = ap.parse_args()
    files = args.parquet or sorted(glob.glob(CULTURAX))
    os.makedirs(args.out, exist_ok=True)
    outs = {s: open(os.path.join(args.out, f"{s}.jsonl"), "w", encoding="utf-8") for s in ("train", "dev", "test")}
    b = Builder()
    counts = {"sentences": 0, "skipped": 0, "segments": 0, "choice": 0, "gold_missing": 0, "mozc_wrong": 0}
    try:
        for path in files:
            for batch in pq.ParquetFile(path).iter_batches(batch_size=512, columns=["text", "url"]):
                for text, url in zip(batch.column("text").to_pylist(), batch.column("url").to_pylist()):
                    doc = url or hashlib.md5(text.encode()).hexdigest()
                    context, taken = "", 0
                    for sentence in SENTENCE.findall(text):
                        sentence = sentence.strip()
                        segs = None
                        if taken < args.per_doc and 8 <= len(sentence) <= 60 and ALLOWED.match(sentence):
                            segs = b.segments(sentence)
                            counts["skipped"] += segs is None
                        if segs:
                            outs[split_of(doc)].write(json.dumps(
                                {"doc": doc, "context": context[-200:], "segments": segs}, ensure_ascii=False) + "\n")
                            taken += 1
                            counts["sentences"] += 1
                            for s in segs:
                                counts["segments"] += 1
                                if len(s["cands"]) >= 2:
                                    counts["choice"] += 1
                                    counts["gold_missing"] += s["surface"] not in s["cands"]
                                    counts["mozc_wrong"] += s["cands"][0] != s["surface"]
                        context += sentence
                        if counts["sentences"] >= args.sentences:
                            return
                    if counts["sentences"] and counts["sentences"] % 2000 < args.per_doc and taken:
                        print(counts, flush=True)
    finally:
        for f in outs.values():
            f.close()
        print(counts)


if __name__ == "__main__":
    main()

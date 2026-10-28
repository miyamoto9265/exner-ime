"""日本語の文章から、生成型の変換モデル(tools/train_gen.py)の学習・評価データを作る。

1文ごとに UniDic で読みに直し、(前の文脈, 読み, 表記) の組にする。
  - 算用数字は漢数字に直してから読みを取る(「300点」→ さんびゃくてん)。表記は元の算用数字のまま
  - 記号(「」・（）など)は読みにもそのまま残す(IME でもそのまま打つ)
  - UniDic が「わたくし」と読む「私」は、8 割を「わたし」にする
  - 英字を含む文や、読みの分からない語を含む文は捨てる
  - 3 割の文は、文頭の何語かを前の文脈に回す(IME では文の途中から変換することもある)
文書ごとに test(5%)・dev(5%)・train(残り)に分ける(make_homophone_data.py と同じ分け方なので、評価の文と重ならない)。

使い方: python tools/make_gen_data.py [--sentences 20000000] [--workers 18] [--out data/gen] [parquet ...]
出力: <out>/<分け方>-<番号>.jsonl.gz。1行に {"ctx", "reading"(ひらがな), "surface"}。1つに最大 SHARD 文。
"""
import argparse
import glob
import gzip
import hashlib
import json
import os
import random
import re
import sys
from multiprocessing import Pool

import pyarrow.parquet as pq

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from make_homophone_data import CULTURAX, KANA_FIELD, SENTENCE, split_of, to_hiragana  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARD = 1_000_000
MAX_CONTEXT = 64
SYMBOLS = set("、。！？「」『』（）・ー〜…―：")
ALLOWED = re.compile(r"^[ぁ-ゖァ-ヺー一-龯々〆ヶ0-9０-９、。！？「」『』（）・〜…―：]+$")
DIGITS = re.compile(r"[0-9０-９]+")
KANJI_DIGIT = "〇一二三四五六七八九"

_tagger = None


def kanji_number(s):
    """算用数字の列を漢数字に(1985 → 千九百八十五)。読めない形(先頭の 0、9 桁以上)は None。"""
    s = s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if len(s) > 8 or (len(s) > 1 and s[0] == "0"):
        return None
    n = int(s)
    if n == 0:
        return "零"
    out = ""
    for unit, name in ((10000, "万"),):
        if n >= unit:
            out += kanji_number(str(n // unit)) + name
            n %= unit
    for unit, name in ((1000, "千"), (100, "百"), (10, "十")):
        d = n // unit
        if d:
            out += ("" if d == 1 else KANJI_DIGIT[d]) + name
        n %= unit
    return out + (KANJI_DIGIT[n] if n else "")


def _init():
    global _tagger
    import MeCab
    import unidic_lite
    _tagger = MeCab.Tagger("-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r " + os.devnull)
    _tagger.parse("")


def tokens(sentence):
    """[(表記, 読み)]。読みの分からない語があれば None。"""
    out = []
    node = _tagger.parseToNode(sentence)
    while node:
        if node.surface:
            f = node.feature.split(",")
            if all(c in SYMBOLS for c in node.surface):
                out.append((node.surface, node.surface))
            elif len(f) > KANA_FIELD and f[KANA_FIELD] not in ("", "*"):
                out.append((node.surface, to_hiragana(f[KANA_FIELD])))
            else:
                return None
        node = node.next
    return out


def examples(args):
    """1文書から [(分け方, 例)]。"""
    text, url, per_doc, seed = args
    doc = url or hashlib.md5(text.encode()).hexdigest()
    split = split_of(doc)
    rng = random.Random(seed)
    out, context = [], ""
    for sentence in SENTENCE.findall(text):
        sentence = sentence.strip()
        if len(out) < per_doc and 4 <= len(sentence) <= 80 and ALLOWED.match(sentence):
            ex = example(context, sentence, rng)
            if ex:
                out.append((split, ex))
        context = (context + sentence)[-MAX_CONTEXT:]
    return out


def example(context, sentence, rng):
    analysed, ok = sentence, True

    def repl(m):
        nonlocal ok
        k = kanji_number(m.group())
        ok = ok and k is not None
        return k or ""

    has_digits = bool(DIGITS.search(sentence))
    if has_digits:
        analysed = DIGITS.sub(repl, sentence)
        if not ok:
            return None
    toks = tokens(analysed)
    if not toks:
        return None
    # UniDic は「私」を「わたくし」と読むが、ふだんは「わたし」と打つことが多い
    toks = [(w, "わたし" if w == "私" and r == "わたくし" and rng.random() < 0.8 else r) for w, r in toks]
    reading = "".join(r for _, r in toks)
    # 数字を含まない文だけ、文頭の何語かを前の文脈に回す(数字は漢数字と表記がずれるので区切りを戻せない)
    if not has_digits and len(toks) > 3 and rng.random() < 0.3:
        cut = rng.randrange(1, len(toks) - 1)
        head = "".join(s for s, _ in toks[:cut])
        context = (context + head)[-MAX_CONTEXT:]
        sentence = sentence[len(head):]
        reading = "".join(r for _, r in toks[cut:])
    if rng.random() < 0.15:
        context = ""
    return {"ctx": context, "reading": reading, "surface": sentence}


class Writer:
    def __init__(self, out, split):
        self.out, self.split, self.n, self.f = out, split, 0, None

    def write(self, ex):
        if self.n % SHARD == 0:
            if self.f:
                self.f.close()
            self.f = gzip.open(os.path.join(self.out, f"{self.split}-{self.n // SHARD:04d}.jsonl.gz"), "wt",
                               encoding="utf-8")
        self.f.write(json.dumps(ex, ensure_ascii=False) + "\n")
        self.n += 1

    def close(self):
        if self.f:
            self.f.close()


def docs(files, per_doc):
    seed = 0
    for path in files:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=1024, columns=["text", "url"]):
            for text, url in zip(batch.column("text").to_pylist(), batch.column("url").to_pylist()):
                seed += 1
                yield text, url, per_doc, seed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("parquet", nargs="*")
    ap.add_argument("--sentences", type=int, default=20_000_000, help="train の文の数")
    ap.add_argument("--eval-sentences", type=int, default=20000, help="dev・test それぞれの文の数")
    ap.add_argument("--per-doc", type=int, default=20)
    ap.add_argument("--workers", type=int, default=18)
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "gen"))
    args = ap.parse_args()
    files = args.parquet or sorted(glob.glob(CULTURAX))
    os.makedirs(args.out, exist_ok=True)
    writers = {s: Writer(args.out, s) for s in ("train", "dev", "test")}
    limit = {"train": args.sentences, "dev": args.eval_sentences, "test": args.eval_sentences}
    pool = Pool(args.workers, initializer=_init)
    try:
        for i, exs in enumerate(pool.imap(examples, docs(files, args.per_doc), chunksize=64)):
            for split, ex in exs:
                if writers[split].n < limit[split]:
                    writers[split].write(ex)
            if i % 100_000 == 0:
                print(i, {s: w.n for s, w in writers.items()}, flush=True)
            if all(writers[s].n >= limit[s] for s in limit):
                break
    finally:
        for w in writers.values():
            w.close()
        pool.terminate()
        print({s: w.n for s, w in writers.items()}, flush=True)


if __name__ == "__main__":
    main()

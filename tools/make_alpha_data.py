"""Broca-α(Exner 0.4)の学習データを作る。文書ごとに、文を (表記, 読み) の語の列にして書き出す。

make_gen_data.py との違い:
  - 読みの検査: UniDic の読みから Mozc の辞書のラティスを作り、表記をつなぐと元の文になる道があるかを調べる
    (tools/lattice.py)。道が無い文は、読み違いか Mozc で出せない表記なので、変換の正解にはしない
  - 評価データとの重複を除く: AJIMEE-Bench・CulturaX の評価文・FineWeb-2 の評価文(とその文脈)と、13 文字の並びが
    一つでも同じ文は、文脈からも消す(文書ごと捨てると、評価の文脈にある定型文のせいで 3 割の文書が消える)
  - 文脈を切り詰めずに文書のまま持つ。文頭を文脈に回す・文末を切るといった加工は学習のときにする
    (語の区切りを持っているので、MeCab を学習中に動かさなくてよい)
文書は url(無ければ本文)で test(5%)・dev(5%)・train(残り)に分ける(make_homophone_data.py と同じ分け方)。

使い方: python tools/make_alpha_data.py --source fineweb2 'data/ext/fineweb2-train/*.parquet' --source aozora <parquet>
          --source kokkai <parquet>
          [--docs 0] [--workers 18] [--out data/alpha]
        出典名を auto にすると、Parquet の source 列(Dejerine)を行ごとの出典にする。
出力: <out>/<分け方>-<番号>.jsonl.gz。1行1文書:
  {"src", "doc", "sents": [[表記, 読み], ...]}
  表記・読みは語ごとに "|" で区切る(「地域|の|暮らし」「ちいき|の|くらし」)。数字を含む文は区切らない(1語)。
  変換の正解にできない文(英字を含む、読めない、ラティスに道が無い)は読みを null にして、文脈としてだけ残す。
"""
import argparse
import glob
import gzip
import hashlib
import json
import os
import sys
from multiprocessing import Pool

import pyarrow.parquet as pq

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_gen_data  # noqa: E402
from lattice import LatticeBuilder, gold_path  # noqa: E402
from make_homophone_data import SENTENCE, split_of  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARD = 200_000  # 1 ファイルの文書の数
NGRAM = 13
MAX_SENTENCE = 100
EVAL_SETS = [
    os.path.join(ROOT, "data", "ext", "AJIMEE-Bench", "JWTD_v2", "v1", "evaluation_items.json"),
    os.path.join(ROOT, "data", "homophones", "test.jsonl"),
    os.path.join(ROOT, "data", "homophones", "dev.jsonl"),
    os.path.join(ROOT, "data", "fineweb2-test", "all.jsonl"),
]

_lat = None
_banned = None


def eval_texts():
    """評価データに出てくる文章(正解・文脈・元の文)をすべて。"""
    for path in EVAL_SETS:
        if not os.path.exists(path):
            print("評価データが無い:", path, file=sys.stderr)
            continue
        if path.endswith(".json"):
            for x in json.load(open(path, encoding="utf-8")):
                yield x["original_text"]
                yield x.get("context_text") or ""
                yield from x["expected_output"]
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                x = json.loads(line)
                yield x.get("context", "")
                yield "".join(s["surface"] for s in x["segments"])


def ngrams(text):
    text = "".join(text.split())
    return {text[i:i + NGRAM] for i in range(len(text) - NGRAM + 1)}


def _init(banned):
    global _lat, _banned
    make_gen_data._init()
    _lat, _banned = LatticeBuilder(), banned


def reachable(reading, surface):
    return gold_path(_lat.build(reading), len(reading), surface) is not None


def sentence(text):
    """[表記, 読み]。正解にできない文は読みを None に。返り値の 2 つめは捨てた理由(使えたら None)。"""
    if not 2 <= len(text) <= MAX_SENTENCE or not make_gen_data.ALLOWED.match(text):
        return [text, None], "chars"
    if make_gen_data.DIGITS.search(text):
        # 数字は漢数字に直して読みを取り、ラティスも漢数字の表記で調べる(表記は算用数字のまま)
        ok = True

        def repl(m):
            nonlocal ok
            k = make_gen_data.kanji_number(m.group())
            ok = ok and k is not None
            return k or ""

        analysed = make_gen_data.DIGITS.sub(repl, text)
        toks = make_gen_data.tokens(analysed) if ok else None
        if not toks:
            return [text, None], "reading"
        reading = "".join(r for _, r in toks)
        if not reachable(reading, analysed):
            return [text, None], "lattice"
        return [text, reading], None
    toks = make_gen_data.tokens(text)
    if not toks or any("|" in s for s, _ in toks):
        return [text, None], "reading"
    reading = "".join(r for _, r in toks)
    if not reachable(reading, text):
        return [text, None], "lattice"
    return ["|".join(s for s, _ in toks), "|".join(r for _, r in toks)], None


def work(args):
    src, doc, text = args
    stats = {"docs": 1, "sents": 0, "ok": 0, "chars": 0, "reading": 0, "lattice": 0, "banned": 0}
    sents = []
    for s in SENTENCE.findall(text):
        s = s.strip()
        if not s:
            continue
        if any(g in _banned for g in ngrams(s)):
            stats["banned"] += 1
            continue
        pair, why = sentence(s)
        sents.append(pair)
        stats["sents"] += 1
        stats[why or "ok"] += 1
    if not stats["ok"]:
        return None, stats
    return (split_of(doc), {"src": src, "doc": doc, "sents": sents}), stats


class Writer:
    def __init__(self, out, split):
        self.out, self.split, self.n, self.f = out, split, 0, None

    def write(self, rec):
        if self.n % SHARD == 0:
            if self.f:
                self.f.close()
            self.f = gzip.open(os.path.join(self.out, f"{self.split}-{self.n // SHARD:04d}.jsonl.gz"), "wt",
                               encoding="utf-8")
        self.f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.n += 1

    def close(self):
        if self.f:
            self.f.close()


def docs(sources):
    """(出典, 文書の名前, 本文)。本文の列は text(国会会議録は speech)、名前は url・speechURL・id のうちあるもの。"""
    for src, files in sources:
        for path in files:
            pf = pq.ParquetFile(path)
            names = pf.schema_arrow.names
            text_col = next(c for c in ("text", "speech") if c in names)
            id_col = next((c for c in ("url", "speechURL", "id") if c in names), None)
            src_col = "source" if src == "auto" and "source" in names else None  # Dejerine: 行ごとの出典
            if src_col and "id" in names:  # Dejerine は url が空のことが多いので、文書 id で分ける
                id_col = "id"
            cols = [c for c in (text_col, id_col, src_col) if c]
            for batch in pf.iter_batches(batch_size=1024, columns=cols):
                d = batch.to_pydict()
                n = len(d[text_col])
                for text, doc, s in zip(d[text_col], d[id_col] if id_col else [None] * n,
                                        d[src_col] if src_col else [src] * n):
                    if text:
                        yield s, doc or hashlib.md5(text.encode()).hexdigest(), text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", nargs=2, action="append", metavar=("NAME", "GLOB"), required=True)
    ap.add_argument("--docs", type=int, default=0, help="読む文書の数の上限(0 で全部)")
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "alpha"))
    args = ap.parse_args()
    sources = [(name, sorted(glob.glob(pattern))) for name, pattern in args.source]
    for name, files in sources:
        print(name, len(files), "ファイル", flush=True)
    banned = set()
    for t in eval_texts():
        banned |= ngrams(t)
    print("評価データの 13 文字の並び:", len(banned), flush=True)
    os.makedirs(args.out, exist_ok=True)
    writers = {s: Writer(args.out, s) for s in ("train", "dev", "test")}
    total = {}
    pool = Pool(args.workers, initializer=_init, initargs=(banned,))
    try:
        for i, (rec, stats) in enumerate(pool.imap_unordered(work, docs(sources), chunksize=32)):
            for k, v in stats.items():
                total[k] = total.get(k, 0) + v
            if rec:
                writers[rec[0]].write(rec[1])
            if i % 100_000 == 0:
                print(i, total, flush=True)
            if args.docs and i + 1 >= args.docs:
                break
    finally:
        pool.terminate()
        for w in writers.values():
            w.close()
        print("合計", total, {s: w.n for s, w in writers.items()}, flush=True)
        with open(os.path.join(args.out, "stats.json"), "w", encoding="utf-8") as f:
            json.dump({"total": total, "docs": {s: w.n for s, w in writers.items()}}, f, ensure_ascii=False)


if __name__ == "__main__":
    main()

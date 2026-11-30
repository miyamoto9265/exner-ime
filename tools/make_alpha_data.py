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
  Dejerine v3 から作るとき(v3 の読み付け):
        python tools/make_alpha_data.py --source auto 'data/dejerine/v3/train/*.parquet' --split train --no-decontam
          --mozc-dir <Mozc の辞書> --kana-aux [--p-alt 0.3] --out data/dejerine-v3-alpha
        (dev は --source auto data/dejerine/v3/dev.parquet --split dev で別に作る)
    v3 の読み付けは tools/readings.py: MeCab の読みに加え、Mozc 辞書の同じ表記の別の読み(描き → かき、私 → わたし)を
    確率で選ぶ。補助動詞と「出来る」はかな書きにする(MCK-Bench の表記の規則)。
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
import random
import re
import sys
from multiprocessing import Pool

import pyarrow.parquet as pq

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_gen_data  # noqa: E402
from lattice import LatticeBuilder, gold_path  # noqa: E402
from make_homophone_data import SENTENCE, split_of  # noqa: E402
import readings as rd  # noqa: E402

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
# v3: 文末の「。！？」が無い行の終わり(会話・SNS の書き方)も文の区切りにする。続く「！！」「？！」も文に含める
SENTENCE_V3 = re.compile(r"[^。！？\n]+(?:[。！？]+|$)", re.M)
_readings = None  # v3: rd.Readings(Mozc の辞書の読みも使う)。None なら MeCab の読みだけ(v2 まで)
_opts = {}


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


def _init(banned, opts=None):
    global _lat, _banned, _readings, _opts
    make_gen_data._init()
    _lat, _banned, _opts = LatticeBuilder(), banned, opts or {}
    if _opts.get("mozc_dir"):
        _readings = rd.Readings(_opts["mozc_dir"])


def reachable(reading, surface):
    return gold_path(_lat.build(reading), len(reading), surface) is not None


def sentence(text, rng=None):
    """[表記, 読み]。正解にできない文は読みを None に。返り値の 2 つめは捨てた理由(使えたら None、
    v3 で Mozc の別の読みを使えたら "alt")。"""
    if _readings is not None and _opts.get("kana_aux"):
        text, _ = rd.kana_aux(_readings.tagger, text)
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
    if _readings is not None:
        return sentence_v3(text, rng or random.Random(text))
    toks = make_gen_data.tokens(text)
    if not toks or any("|" in s for s, _ in toks):
        return [text, None], "reading"
    reading = "".join(r for _, r in toks)
    if not reachable(reading, text):
        return [text, None], "lattice"
    return ["|".join(s for s, _ in toks), "|".join(r for _, r in toks)], None


def sentence_v3(text, rng):
    """v3 の読み付け: 語ごとに MeCab の読みか Mozc の別の読みを確率で選ぶ(tools/readings.py)。
    選んだ読みでラティスに道が無ければ MeCab の読みに戻す。"""
    toks = _readings.tokens(text)
    if not toks or any("|" in s for s, _, _ in toks):
        return [text, None], "reading"
    p_alt = _opts.get("p_alt", 0.3)
    mecab = [k for _, k, _ in toks]
    picked = [rd.sample(rd.mix(s, k, alt, p_alt), rng) for s, k, alt in toks]
    surface = "|".join(s for s, _, _ in toks)
    if picked != mecab and reachable("".join(picked), text):
        return [surface, "|".join(picked)], "alt"
    if not reachable("".join(mecab), text):
        return [text, None], "lattice"
    return [surface, "|".join(mecab)], None


def work(args):
    src, doc, text = args
    stats = {"docs": 1, "sents": 0, "ok": 0, "alt": 0, "chars": 0, "reading": 0, "lattice": 0, "banned": 0}
    sents = []
    rng = random.Random(f"{_opts.get('seed', 0)}:{doc}")
    for s in (SENTENCE_V3 if _readings is not None else SENTENCE).findall(text):
        s = s.strip()
        if not s:
            continue
        if _banned and any(g in _banned for g in ngrams(s)):
            stats["banned"] += 1
            continue
        pair, why = sentence(s, rng)
        sents.append(pair)
        stats["sents"] += 1
        if why == "alt":
            stats["alt"] += 1
            why = None
        stats[why or "ok"] += 1
    if not stats["ok"]:
        return None, stats
    split = _opts.get("split", "hash")
    return (split_of(doc) if split == "hash" else split, {"src": src, "doc": doc, "sents": sents}), stats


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
    # v3(Dejerine v3 から作るとき)
    ap.add_argument("--mozc-dir", help="Mozc の辞書(dictionary*.txt と id.def)。付けると Mozc の別の読みも使う(v3)")
    ap.add_argument("--p-alt", type=float, default=0.3, help="Mozc の別の読みの分布から選ぶ確率(v3)")
    ap.add_argument("--kana-aux", action="store_true", help="補助動詞と「出来る」をかな書きにする(v3、--mozc-dir と一緒に)")
    ap.add_argument("--split", default="hash", choices=("hash", "train", "dev", "test"),
                    help="hash は文書の名前で train/dev/test に分ける(v2 まで)。ほかは全部をその分け方に入れる"
                         "(Dejerine は dev・test を分けてあるので、train/ は train、dev.parquet は dev にする)")
    ap.add_argument("--no-decontam", action="store_true",
                    help="評価データとの重なりを消さない(Dejerine v3 は作る段階で消してある)")
    ap.add_argument("--seed", type=int, default=0, help="読みを選ぶ乱数の種(文書の名前と合わせて使う)")
    args = ap.parse_args()
    if args.kana_aux and not args.mozc_dir:
        ap.error("--kana-aux は --mozc-dir と一緒に使う")
    opts = {"mozc_dir": args.mozc_dir, "p_alt": args.p_alt, "kana_aux": args.kana_aux, "split": args.split,
            "seed": args.seed}
    sources = [(name, sorted(glob.glob(pattern))) for name, pattern in args.source]
    for name, files in sources:
        print(name, len(files), "ファイル", flush=True)
    banned = set()
    if not args.no_decontam:
        for t in eval_texts():
            banned |= ngrams(t)
    print("評価データの 13 文字の並び:", len(banned), flush=True)
    os.makedirs(args.out, exist_ok=True)
    writers = {s: Writer(args.out, s) for s in ("train", "dev", "test")}
    total = {}
    pool = Pool(args.workers, initializer=_init, initargs=(banned, opts))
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
            json.dump({"total": total, "docs": {s: w.n for s, w in writers.items()},
                       "options": {k: v for k, v in vars(args).items() if k != "source"}}, f, ensure_ascii=False)


if __name__ == "__main__":
    main()

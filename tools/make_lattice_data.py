"""日本語の文章から、ラティス型モデル(tools/train_lattice.py)の学習・評価データを作る。

1文ごとに、UniDic で読みに直し、読みから Mozc の辞書のラティスを作り(tools/lattice.py)、
表記をつなぐと元の文になる道筋をすべてまとめた網(正解の網)を作る。正解の道が無い文は捨てる。
同じ表記になる区切り方は何通りもあるので、1本に決めずに網のまま持つ(学習では網全体の確率を上げる)。
IME では文の途中から変換することもあるので、半分の文は、文頭の何語かを前の文脈に回す。
文書ごとに test(5%)・dev(5%)・train(残り)に分ける(make_homophone_data.py と同じ分け方)。

使い方: python tools/make_lattice_data.py [--sentences 300000] [--workers 16] [--out data/lattice] [parquet ...]
出力: <out>/<分け方>-<番号>.pkl。1つに最大 SHARD 文。中身は dict:
  ctx, reading, gold: 文字列のリスト
  words: このファイルで使う表記の一覧
  start, end: uint8、word: int32(words の番号)、cost: int16(Mozc のコスト)… 辺ごと。edge_off: 文ごとの辺の範囲
  gold_pos: uint8(正解の網の状態ごとの読みの位置)、state_off: 文ごとの範囲
  gold_edge, gold_from, gold_to: int32/int16/int16(正解の網の遷移。辺の番号は文の中での番号)、trans_off
"""
import argparse
import glob
import hashlib
import os
import pickle
import random
import sys
from multiprocessing import Pool

import numpy as np
import pyarrow.parquet as pq

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lattice import LatticeBuilder, gold_dag  # noqa: E402
from make_homophone_data import ALLOWED, CULTURAX, SENTENCE, Builder, split_of  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARD = 20000
MAX_CONTEXT = 64

_tok = _lat = None


def _init():
    global _tok, _lat
    _tok, _lat = Builder(), LatticeBuilder()


def work(args):
    """1文書を処理して [(分け方, 文脈, 読み, 正解, 辺, 道)] と数を返す。"""
    doc, text, seed, per_doc = args
    rng = random.Random(seed)
    out, stats = [], {"no_reading": 0, "no_path": 0}
    context = ""
    for sentence in SENTENCE.findall(text):
        sentence = sentence.strip()
        if len(out) < per_doc and 6 <= len(sentence) <= 60 and ALLOWED.match(sentence):
            toks = _tok.tokens(sentence)
            if not toks:
                stats["no_reading"] += 1
            else:
                cut = rng.randrange(1, len(toks) // 2 + 1) if len(toks) >= 4 and rng.random() < 0.5 else 0
                ctx = (context + "".join(s for s, _ in toks[:cut]))[-MAX_CONTEXT:]
                reading = "".join(r for _, r in toks[cut:])
                gold = "".join(s for s, _ in toks[cut:])
                edges = _lat.build(reading)
                dag = gold_dag(edges, len(reading), gold)
                if dag is None:
                    stats["no_path"] += 1
                else:
                    out.append((split_of(doc), ctx, reading, gold, edges, dag))
        context += sentence
    return out, stats


def docs(files, seed):
    rng = random.Random(seed)
    for path in files:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=512, columns=["text", "url"]):
            for text, url in zip(batch.column("text").to_pylist(), batch.column("url").to_pylist()):
                yield url or hashlib.md5(text.encode()).hexdigest(), text, rng.random()


class Writer:
    def __init__(self, out, split):
        self.out, self.split, self.n = out, split, 0
        self.reset()

    def reset(self):
        self.ctx, self.reading, self.gold, self.words, self.wid = [], [], [], [], {}
        self.edges, self.edge_off = [], [0]
        self.gold_pos, self.state_off, self.trans, self.trans_off = [], [0], [], [0]

    def add(self, ctx, reading, gold, edges, dag):
        for s, e, w, c in edges:
            if w not in self.wid:
                self.wid[w] = len(self.words)
                self.words.append(w)
            self.edges.append((s, e, self.wid[w], c))
        self.edge_off.append(len(self.edges))
        positions, trans = dag
        self.gold_pos.extend(positions)
        self.state_off.append(len(self.gold_pos))
        self.trans.extend(trans)
        self.trans_off.append(len(self.trans))
        self.ctx.append(ctx)
        self.reading.append(reading)
        self.gold.append(gold)
        if len(self.ctx) >= SHARD:
            self.flush()

    def flush(self):
        if not self.ctx:
            return
        e = np.array(self.edges, dtype=np.int64).reshape(-1, 4)
        t = np.array(self.trans, dtype=np.int64).reshape(-1, 3)
        data = {"ctx": self.ctx, "reading": self.reading, "gold": self.gold, "words": self.words,
                "start": e[:, 0].astype(np.uint8), "end": e[:, 1].astype(np.uint8),
                "word": e[:, 2].astype(np.int32), "cost": np.clip(e[:, 3], -32768, 32767).astype(np.int16),
                "edge_off": np.array(self.edge_off, dtype=np.int64),
                "gold_pos": np.array(self.gold_pos, dtype=np.uint8), "state_off": np.array(self.state_off, dtype=np.int64),
                "gold_edge": t[:, 0].astype(np.int32), "gold_from": t[:, 1].astype(np.int16),
                "gold_to": t[:, 2].astype(np.int16), "trans_off": np.array(self.trans_off, dtype=np.int64)}
        with open(os.path.join(self.out, f"{self.split}-{self.n:04d}.pkl"), "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
        self.n += 1
        self.reset()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("parquet", nargs="*")
    ap.add_argument("--sentences", type=int, default=300000)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--per-doc", type=int, default=5)
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "lattice"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--splits", default="train,dev,test", help="書き出す分け方(例: dev,test だけ作り直す)")
    args = ap.parse_args()
    keep = set(args.splits.split(","))
    files = args.parquet or sorted(glob.glob(CULTURAX))
    os.makedirs(args.out, exist_ok=True)
    writers = {s: Writer(args.out, s) for s in ("train", "dev", "test") if s in keep}
    total, stats = 0, {"no_reading": 0, "no_path": 0}
    jobs = ((doc, text, seed, args.per_doc) for doc, text, seed in docs(files, args.seed))
    with Pool(args.workers, initializer=_init) as pool:
        for out, st in pool.imap(work, jobs, chunksize=16):
            for k in stats:
                stats[k] += st[k]
            for split, *rest in out:
                if split in writers:
                    writers[split].add(*rest)
                total += 1
            if total >= args.sentences:
                break
            if total and total % 10000 < len(out):
                print(f"{total} 文 {stats}", flush=True)
        # 並列処理を止める前に書き出す(止めるときに送信中のデータとぶつかって落ちることがある)
        for w in writers.values():
            w.flush()
        print(f"完了 {total} 文 {stats}", flush=True)
        try:
            pool.terminate()
        except Exception:
            pass


if __name__ == "__main__":
    main()

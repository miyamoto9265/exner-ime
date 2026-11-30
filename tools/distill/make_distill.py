"""蒸留用の学習の例を作る(Werni の対照学習 --examples で読む形)。

Cajal 形式のシャードから、本番と同じ切り方(examples_of、文脈 64 字・読み 20 字で分割、--juu-var)で例を作り、
そのまま 1 行ずつ書き出す。取り違えやすい語(hard_words.tsv の率が --hard-rate 以上の語。文の語の区切りで照合し、その表記と読みが
例の表記と読みの両方に入る例)には、Werni の上位 K 本 + 正解の候補と、教師(genmai-310M)の log p を付ける。

  {"ctx", "reading", "gold"}                         ふつうの例
  {"ctx", "reading", "gold", "cands", "tlp"}         教師の点数付きの例(cands[0] が正解)

例の並びは作った順(文書の順)のまま。どの例に教師の点数を付けるかは語だけで決め、例を選んだり増やしたりしない。

使い方: python tools/distill/make_distill.py --data DIR --shards train-0032 --werni models/v1-cj1-5000k/ema.pt
          --out distill-0032.jsonl.gz [--limit N] [--k 8]
"""
import argparse
import glob
import gzip
import json
import os
import random
import sys
import time

import torch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import train_werni as T  # noqa: E402
from teacher import Teacher  # noqa: E402


def load_hard(path, rate):
    hard = {}
    with open(path, encoding="utf-8") as f:
        next(f)
        for line in f:
            r, w, _, _, x = line.rstrip("\n").split("\t")
            if float(x) >= rate:
                hard.setdefault(w, set()).add(r)
    return hard


def sent_hard(hard, sent):
    """文の語(表記|… と 読み|… の組)のうち、取り違えやすい語の (表記, 読み)。"""
    if not sent or not sent[1]:
        return set()
    surf, read = sent[0].split("|"), sent[1].split("|")
    return {(w, r) for w, r in zip(surf, read) if r in hard.get(w, ())}


def is_hard(words, reading, gold):
    return any(w in gold and r in reading for w, r in words)


def load_werni(path, dev):
    d = os.path.dirname(path)
    base = open(os.path.join(d, "base.txt")).read().strip()
    tok = T.AutoTokenizer.from_pretrained(d)
    cfg = json.load(open(os.path.join(d, T.CONFIG)))
    model = T.Model(base)
    model.load_state_dict(torch.load(path, map_location="cpu"))
    return model.to(dev).eval(), T.Collator(tok, cfg.get("ctx_tokens", T.MAX_CTX))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--shards", required=True, help="カンマ区切りのシャード名(拡張子なし)")
    ap.add_argument("--werni", required=True, help="候補を出す Werni の重み(.pt、横に base.txt など)")
    ap.add_argument("--teacher", default="subdiox/genmai-310M")
    ap.add_argument("--hard", default="/mnt/project-files/cajal/pairs/hard_words.tsv")
    ap.add_argument("--hard-rate", type=float, default=0.03)
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=0, help="書き出す例の数の上限(0 で全部)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--juu-var", type=float, default=0.3)
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--part", default="0/1", help="i/n: 文書の行番号 %% n == i の文書だけ扱う(複数プロセスで分けるとき)")
    args = ap.parse_args()
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    hard = load_hard(args.hard, args.hard_rate)
    model, coll = load_werni(args.werni, dev)
    teacher = Teacher(args.teacher, dev)
    builder, rng = T.Builder(), random.Random(args.seed)
    paths = [os.path.join(args.data, s + ".jsonl.gz") for s in args.shards.split(",")]
    n_all = n_hard = 0
    t0 = time.perf_counter()
    pend = []

    def flush(out):
        nonlocal n_hard
        hard_idx = [k for k, x in enumerate(pend) if x[1] is not None]
        if hard_idx:
            exs = [pend[k][1] for k in hard_idx]
            with torch.inference_mode():
                nb = T.decode(model, coll, exs, dev, args.k)
            items = []
            for ex, hyp in zip(exs, nb):
                cands = [ex["gold"]] + [t for _, t in hyp if t != ex["gold"]][:args.k]
                items.append((ex["ctx"], ex["reading"], cands))
            tlp = teacher.score(items)
            for k, it, lp in zip(hard_idx, items, tlp):
                pend[k][0].update(cands=it[2], tlp=[round(x, 3) for x in lp])
            n_hard += len(hard_idx)
        for rec, _ in pend:
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
        pend.clear()

    with gzip.open(args.out, "wt", encoding="utf-8") as out:
        for p in paths:
            pi, pn = map(int, args.part.split("/"))
            with gzip.open(p, "rt", encoding="utf-8") as f:
                for li, line in enumerate(f):
                    if li % pn != pi:
                        continue
                    sents = json.loads(line)["sents"]
                    for i, (_, r) in enumerate(sents):
                        if not r:
                            continue
                        words = sent_hard(hard, sents[i]) | sent_hard(hard, sents[i + 1] if i + 1 < len(sents) else None)
                        for ex in T.examples_of(sents, i, rng, T.CTX_CHARS, 20, True):
                            if args.juu_var and "じゅっ" in ex[1] and T.NUM_TEN.search(ex[2]) and rng.random() < args.juu_var:
                                ex = (ex[0], ex[1].replace("じゅっ", "じっ"), ex[2])
                            built = builder.example(*ex)
                            if built is None:
                                continue
                            rec = {"ctx": ex[0], "reading": ex[1], "gold": ex[2]}
                            pend.append((rec, built if is_hard(words, ex[1], ex[2]) else None))
                            n_all += 1
                            if len(pend) >= args.batch:
                                flush(out)
                            if args.limit and n_all >= args.limit:
                                break
                        if args.limit and n_all >= args.limit:
                            break
                    if n_all % 20000 < 2 and n_all:
                        dt = time.perf_counter() - t0
                        print(f"{n_all} 例(教師付き {n_hard})、{n_all / dt:.0f} 例/秒", flush=True)
                    if args.limit and n_all >= args.limit:
                        break
            if args.limit and n_all >= args.limit:
                break
        flush(out)
    dt = time.perf_counter() - t0
    print(f"done {n_all} 例(教師付き {n_hard} = {n_hard / max(1, n_all):.1%})、{dt:.0f}s、{n_all / dt:.1f} 例/秒", flush=True)


if __name__ == "__main__":
    main()

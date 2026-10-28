"""2 段構えの変換を評価する。ラティス型モデル(tools/train_lattice.py)で文の候補を上位 k 本出し、
手元の言語モデル(local_lm)で文全体の対数確率を足して並べ替える。

--gen <フォルダー> を付けると、言語モデルの代わりに生成型モデル(tools/train_gen.py)の
log P(候補 | 文脈, 読み) で採点する。
点数 = 言語モデルの対数確率 + w × ラティスの点数。w をいくつか試し、文正解率と、正解が候補に入る割合(上限)を出す。
候補と点数は <データ>.rerank.<ラティス>.<言語モデル>.k<k>.<件数>.jsonl に書くので、w を変えて測り直すときは計算を省く。

使い方: python tools/eval_rerank.py <データ> --lattice models/lattice-v1 [--model-dir models/lm] [--k 16]
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eval_sentence import AJIMEE, cer, load, local_lm  # noqa: E402

WEIGHTS = (0.0, 0.25, 0.5, 1.0, 2.0, 4.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data", nargs="?", default=AJIMEE)
    ap.add_argument("--lattice", default="models/lattice-v1")
    ap.add_argument("--model-dir", default=local_lm.MODEL_DIR)
    ap.add_argument("--gen", help="生成型モデルのフォルダー。付けると言語モデルの代わりに使う")
    ap.add_argument("--k", type=int, default=16)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    items = load(args.data)
    if args.limit:
        items = items[:args.limit]
    scorer = os.path.basename(os.path.normpath(args.gen or args.model_dir))
    tag = f"{os.path.basename(os.path.normpath(args.lattice))}.{scorer}.k{args.k}"
    cache = f"{args.data}.rerank.{tag}.{len(items)}.jsonl"
    done = []
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            done = [json.loads(line) for line in f]
    if len(done) < len(items):
        from train_lattice import Converter
        conv = Converter(args.lattice)
        if args.gen:
            from train_gen import Generator
            gen = Generator(args.gen)
        else:
            lm = local_lm.Model(args.model_dir)
        with open(cache, "a", encoding="utf-8") as out:
            for context, reading, _ in items[len(done):]:
                t = time.perf_counter()
                cands = conv.nbest(context[-64:], reading, args.k)
                t1 = time.perf_counter()
                if args.gen:
                    lp = gen.score(context, reading, [c for _, c in cands])
                else:
                    ctx = [local_lm.BOS] + lm.encode(context)[-local_lm.MAX_CONTEXT:] if context else [local_lm.BOS]
                    lp = lm.continuations(ctx, [lm.encode(c) for _, c in cands])
                t2 = time.perf_counter()
                r = {"cands": [c for _, c in cands], "lat": [s for s, _ in cands], "lm": lp,
                     "ms_lat": (t1 - t) * 1000, "ms_lm": (t2 - t1) * 1000}
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
                out.flush()
                done.append(r)

    n = len(items)
    oracle = sum(any(c in refs for c in r["cands"]) for r, (_, _, refs) in zip(done, items))
    top1 = sum(r["cands"][0] in refs for r, (_, _, refs) in zip(done, items))
    ms = sorted(r["ms_lat"] + r["ms_lm"] for r in done)
    print(f"データ {args.data}: {n} 文  候補 {args.k} 本  1文 中央値 {ms[n // 2]:.0f}ms "
          f"(ラティス {sorted(r['ms_lat'] for r in done)[n // 2]:.0f}ms)")
    print(f"  ラティスの1位 {top1 / n:6.1%}   正解が候補に入る割合 {oracle / n:6.1%}")
    for w in WEIGHTS:
        hyps = [max(zip(r["cands"], r["lm"], r["lat"]), key=lambda x: x[1] + w * x[2])[0] for r in done]
        ok = sum(h in refs for h, (_, _, refs) in zip(hyps, items))
        cers = sum(min(cer(ref, h) for ref in refs) for h, (_, _, refs) in zip(hyps, items)) / n
        print(f"  w={w:<5g} 文正解率 {ok / n:6.1%}  CER {cers:.4f}")


if __name__ == "__main__":
    main()

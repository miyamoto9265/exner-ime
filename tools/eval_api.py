"""Decisions API の精度を、tools/make_homophone_data.py のデータで測る(手元のモデルと比べるため)。

0.3 までの IME と同じリクエスト(tools/decisions_api.py)を1文に1回送り、文の中の候補が2つ以上ある文節をまとめて聞く。
結果は <データ>.api.jsonl に1文ずつ追記するので、止めても続きから測れる。

使い方: python tools/eval_api.py <データ> [--limit N] [--sample N --seed 0]
       python tools/eval_api.py <データ> --report <手元のモデルの採点結果(eval_local.py の .scores.jsonl)>
  --sample: 先頭からではなく、無作為に N 文を選ぶ
  --report: 測り終えた文節について、API・手元のモデル・両方を組み合わせたときの正解率を比べる
API キーは tools/decisions_api.py の get_key で取る。費用がかかるので、まず少ない文数で試す。
"""
import argparse
import json
import os
import random
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decisions_api  # noqa: E402


def report(data, scores_path, strict):
    from notation import same_word
    correct = (lambda a, b: a == b) if strict else same_word
    with open(data, encoding="utf-8") as f:
        examples = [json.loads(line) for line in f]
    with open(scores_path, encoding="utf-8") as f:
        local = [json.loads(line) for line in f]
    # eval_local.py と同じ順に、対象の文節(候補が2つ以上で、正解が候補にある)を並べる
    where = [(n, i) for n, ex in enumerate(examples) for i, s in enumerate(ex["segments"])
             if len(s["cands"]) >= 2 and s["surface"] in s["cands"]]
    assert len(where) == len(local), (len(where), len(local))
    api, ms = {}, []
    with open(data + ".api.jsonl", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            ms.append(r["ms"])
            for i, p in zip(r["ask"], r["probs"]):
                api[(r["n"], i)] = max(p, key=p.get) if p else None
    rows = []
    for (n, i), (_, mozc, gold, cands, cond, _prior) in zip(where, local):
        if (n, i) not in api:
            continue
        order = sorted(zip(cond, cands), reverse=True)
        rows.append((gold, mozc, api[(n, i)], order[0][1], order[0][0] - order[1][0]))
    k = len(rows)
    if not k:
        raise SystemExit("まだ API の結果がありません")
    acc = lambda col: sum(r[col] is not None and correct(r[col], r[0]) for r in rows) / k
    ms.sort()
    print(f"文節 {k}(API に聞いた文 {len(ms)})、{'表記まで同じときだけ正解' if strict else '表記ゆれも正解に数える'}")
    print(f"  Mozc の1位       {acc(1):.2%}")
    print(f"  API              {acc(2):.2%}  1文の応答 中央値 {ms[len(ms) // 2]:.0f}ms、95%点 {ms[int(len(ms) * .95)]:.0f}ms")
    print(f"  手元のモデルだけ {acc(3):.2%}")
    for th in (2, 2.75, 4, 6):
        mixed = sum(correct(r[3] if r[4] >= th else (r[2] or r[1]), r[0]) for r in rows) / k
        share = sum(r[4] >= th for r in rows) / k
        print(f"  手元(差 {th} 以上)+ API  {mixed:.2%}(手元で決める {share:.1%})")
    unsure = [r for r in rows if r[4] < 2.75]
    if unsure:
        u = len(unsure)
        print(f"  手元のモデルが迷う文節(差 2.75 未満、{u} 件)だけ: API {sum(r[2] is not None and correct(r[2], r[0]) for r in unsure) / u:.2%}、"
              f"手元 {sum(correct(r[3], r[0]) for r in unsure) / u:.2%}、Mozc {sum(correct(r[1], r[0]) for r in unsure) / u:.2%}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--report", help="手元のモデルの採点結果(.scores.jsonl)。測らずに比べるだけ")
    ap.add_argument("--strict", action="store_true", help="表記ゆれも外れに数える")
    args = ap.parse_args()
    if args.report:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        report(args.data, args.report, args.strict)
        return

    with open(args.data, encoding="utf-8") as f:
        examples = [json.loads(line) for line in f]
    order = list(range(len(examples)))
    if args.sample:
        random.Random(args.seed).shuffle(order)
        order = sorted(order[:args.sample])
    else:
        order = order[:args.limit]
    out_path = args.data + ".api.jsonl"
    done = set()
    if os.path.exists(out_path):
        with open(out_path, encoding="utf-8") as f:
            done = {json.loads(line)["n"] for line in f}
    key = decisions_api.get_key()
    if not key:
        raise SystemExit("API キーがありません")
    with open(out_path, "a", encoding="utf-8") as out:
        for n in order:
            if n in done:
                continue
            ex = examples[n]
            segs = [(s["reading"], s["cands"]) for s in ex["segments"]]
            ask = [i for i, (_, c) in enumerate(segs) if len(c) >= 2]
            if not ask:
                continue
            t = time.perf_counter()
            try:
                probs = decisions_api.ask(key, ex["context"], segs, ask)
            except Exception as e:
                print(f"{n}: {e}", file=sys.stderr)
                continue
            ms = (time.perf_counter() - t) * 1000
            out.write(json.dumps({"n": n, "ms": ms, "ask": ask, "probs": probs}, ensure_ascii=False) + "\n")
            out.flush()
            print(f"{n}: {len(ask)} 文節 {ms:.0f}ms", flush=True)


if __name__ == "__main__":
    main()

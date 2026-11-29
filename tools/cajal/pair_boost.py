"""紛らわしい同音異義語の組の文を、シャードでの比率のまま足すための追加ファイルを作る。

同じ読みの組(読みのまとまり)の中では、どの語の文も同じ割合で抜き出すので、組の中の語の比率はシャードでの比率のまま。
読みのまとまりごとの量には上限 C を置く(出現が C 以下のまとまりは全部、多いものは C / 出現数 の割合)。
一部のまとまりは増やさずに残し(--holdout)、増やしたまとまりとの取り違え率の変わり方で効き目を測る。

  1) 数える:  python pair_boost.py count  counts.json  shard1.jsonl.gz [...]  --pairs hard_pairs_r1.json [more.json ...]
  2) 決める:  python pair_boost.py plan   counts.json  plan.json  --target 32000000 --holdout 0.2 --seed 1
  3) 作る:    python pair_boost.py build  plan.json  out_dir  shard1.jsonl.gz [...]  --files 30

出力の文書は Cajal の形(src, doc, sents, cj)に rep と must を足したもの。rep[i] = 1 の文だけから例を作り(他は 0)、
must[i] = [[表記, 読み], ...] の語が変換範囲に入る例だけを使う(train_werni.py の Stream)。文脈に要らない文は ["", None] にして小さくする。
組の表は hard_pairs_r1.json の形([{"read", "a", "b", ...}])。
"""
import argparse, collections, gzip, hashlib, json, os, sys

CTX_SENTS = 8   # train_werni.cajal_examples が前の文を文脈に使う数


def load_groups(paths):
    g = collections.defaultdict(set)
    for p in paths:
        for x in json.load(open(p, encoding="utf-8")):
            g[x["read"]] |= {x["a"], x["b"]}
    return g


def hits(doc, groups):
    """文ごとに、組の語 (読み, 表記) の集合。"""
    out = []
    for s, r in doc["sents"]:
        h = set()
        if r:
            sw, rw = s.split("|"), r.split("|")
            if len(sw) == len(rw):
                h = {(b, a) for a, b in zip(sw, rw) if b in groups and a in groups[b]}
        out.append(h)
    return out


def count(a):
    groups = load_groups(a.pairs)
    cnt = collections.defaultdict(collections.Counter)
    for p in a.files:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                for h in hits(json.loads(line), groups):
                    for r, w in h:
                        cnt[r][w] += 1
        print(p, sum(sum(c.values()) for c in cnt.values()), file=sys.stderr, flush=True)
    json.dump({"pairs": [os.path.basename(p) for p in a.pairs], "files": len(a.files),
               "groups": {r: sorted(ws) for r, ws in groups.items()}, "counts": cnt},
              open(a.out, "w", encoding="utf-8"), ensure_ascii=False)


def held(r, seed, frac):
    return int(hashlib.md5(f"{seed}:{r}".encode()).hexdigest(), 16) % 10000 < frac * 10000


def plan(a):
    d = json.load(open(a.counts, encoding="utf-8"))
    n = {r: sum(c.values()) for r, c in d["counts"].items()}
    hold = sorted(r for r in n if held(r, a.seed, a.holdout))
    use = {r: v for r, v in n.items() if r not in set(hold)}
    lo, hi = 1, max(use.values())
    while lo < hi:                                     # 上限 C: 足す量の合計が target になる最小の値
        c = (lo + hi) // 2
        if sum(min(v, c) for v in use.values()) < a.target:
            lo = c + 1
        else:
            hi = c
    rate = {r: min(1.0, lo / v) for r, v in use.items()}
    plan = {"cap": lo, "target": a.target, "expected": sum(min(v, lo) for v in use.values()),
            "holdout": hold, "holdout_frac": a.holdout, "seed": a.seed, "rate": rate,
            "groups": {r: d["groups"][r] for r in use}, "pairs": d["pairs"]}
    json.dump(plan, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps({k: plan[k] for k in ("cap", "expected")} | {"use": len(use), "holdout": len(hold),
                      "full": sum(1 for v in rate.values() if v >= 1)}), file=sys.stderr)


def build(a):
    p = json.load(open(a.plan, encoding="utf-8"))
    groups, rate = {r: set(ws) for r, ws in p["groups"].items()}, p["rate"]
    os.makedirs(a.out, exist_ok=True)
    outs = [gzip.open(os.path.join(a.out, f"boost-{k:04d}.jsonl.gz"), "wt", encoding="utf-8") for k in range(a.files)]
    sizes, stats = [0] * a.files, collections.Counter()
    for path in a.files_in:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                doc = json.loads(line)
                hs = hits(doc, groups)
                # 文ごとの乱数は文書 id と文の番号から決める(作り直しても同じ文が選ばれる)
                rep = [0] * len(hs)
                must = [None] * len(hs)
                for i, h in enumerate(hs):
                    if not h:
                        continue
                    q = max(rate[r] for r, _ in h)
                    u = int(hashlib.md5(f"{p['seed']}:{doc['doc']}:{i}".encode()).hexdigest()[:8], 16) / 2 ** 32
                    if u < q:
                        rep[i], must[i] = 1, [[w, r] for r, w in sorted(h)]
                        stats["sents"] += 1
                        stats["words"] += len(h)
                if not any(rep):
                    continue
                keep = set()
                for i, k in enumerate(rep):
                    if k:
                        keep.update(range(max(0, i - CTX_SENTS), i + 1))
                last = max(keep)
                sents = [s if i in keep else ["", None] for i, s in enumerate(doc["sents"][:last + 1])]
                cj = [c if i in keep else None for i, c in enumerate(doc["cj"][:last + 1])]
                out = {"src": doc["src"], "doc": doc["doc"], "sents": sents, "cj": cj,
                       "rep": rep[:last + 1], "must": must[:last + 1]}
                k = sizes.index(min(sizes))                  # 選んだ文の数が揃うように振り分ける
                outs[k].write(json.dumps(out, ensure_ascii=False) + "\n")
                sizes[k] += sum(rep)
                stats["docs"] += 1
        print(path, dict(stats), file=sys.stderr, flush=True)
    for o in outs:
        o.close()
    json.dump({"plan": os.path.basename(a.plan), "inputs": [os.path.basename(x) for x in a.files_in],
               "stats": stats, "sizes": sizes}, open(os.path.join(a.out, "BOOST.json"), "w"), ensure_ascii=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("count"); c.add_argument("out"); c.add_argument("files", nargs="+"); c.add_argument("--pairs", nargs="+", required=True)
    q = sub.add_parser("plan"); q.add_argument("counts"); q.add_argument("out")
    q.add_argument("--target", type=int, default=32_000_000); q.add_argument("--holdout", type=float, default=0.2); q.add_argument("--seed", type=int, default=1)
    b = sub.add_parser("build"); b.add_argument("plan"); b.add_argument("out"); b.add_argument("files_in", nargs="+"); b.add_argument("--files", type=int, default=30)
    a = ap.parse_args()
    {"count": count, "plan": plan, "build": build}[a.cmd](a)

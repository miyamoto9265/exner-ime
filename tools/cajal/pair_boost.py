"""紛らわしい同音異義語の組の文を、シャードでの比率のまま足すための追加ファイルを作る。

読みのまとまり(組の語の読み)ごとに、その読みの語は組に入っていない語やかなも含めて全部同じ割合で抜き出すので、
読みの中の語の比率はシャードでの比率のまま(組の語だけを増やすと、感じ/幹事 の 感じ のような組の外の語の割合が下がる)。
組の語が読みのごく一部の読み(に・は・ない・かんじ など)も読みごと抜く(組の語はほとんど増えないが比率は崩さない)。
--min-share を与えると、組の語がその割合未満の読みだけは組の語だけを手元の出現まで抜く(比率は少しずれる)。
読みのまとまりごとの量は同じ C(--per-group で指定、なければ合計が --target になる値)。出現が C に満たないまとまりは
--max-rep 回まで同じ文を繰り返して使う(足りない分は Web から掘った文で足す)。
一部のまとまりは増やさずに残し(--holdout)、増やしたまとまりとの取り違え率の変わり方で効き目を測る。

  1) 数える:  python pair_boost.py count  counts.json  shard1.jsonl.gz [...]  --pairs hard_pairs_r1.json [more.json ...]
  2) 決める:  python pair_boost.py plan   counts.json  plan.json  --per-group 8000 --holdout 0.2 --seed 1
  3) 作る:    python pair_boost.py build  plan.json  out_dir  shard1.jsonl.gz [...]  --files 30
  掘った文で足りない読みを埋める: python pair_boost.py topup plan.json mined-counts.json plan-m.json → build plan-m.json ...

出力の文書は Cajal の形(src, doc, sents, cj)に rep と must を足したもの。rep[i] > 0 の文だけから rep[i] 回ずつ例を作り(他は 0)、
must[i] = [[表記, 読み], ...] の語が変換範囲に入る例だけを使う(train_werni.py の Stream)。文脈に要らない文は ["", None] にして小さくする。
組の表は hard_pairs_r1.json の形([{"read", "a", "b", ...}])。
"""
import argparse, collections, gzip, hashlib, json, os, sys

CTX_SENTS = 8   # train_werni.cajal_examples が前の文を文脈に使う数


def load_groups(paths, keep=None):
    """読み → 組の語の集合。keep を渡すと、取り違え以外の出どころ(src が errors 以外、東京堂など)の組を含む読みを入れる。"""
    g = collections.defaultdict(set)
    for p in paths:
        for x in json.load(open(p, encoding="utf-8")):
            g[x["read"]] |= {x["a"], x["b"]}
            if keep is not None and x.get("src", "errors") != "errors":
                keep.add(x["read"])
    return g


def hits(doc, groups, whole=()):
    """文ごとに、組の語 (読み, 表記) の集合。whole の読みは組の外の語も含める。"""
    out = []
    for s, r in doc["sents"]:
        h = set()
        if r:
            sw, rw = s.split("|"), r.split("|")
            if len(sw) == len(rw):
                h = {(b, a) for a, b in zip(sw, rw) if b in groups and (b in whole or a in groups[b])}
        out.append(h)
    return out


def count(a):
    keep = set()
    groups = load_groups(a.pairs, keep)
    cnt = collections.defaultdict(collections.Counter)
    for p in a.files:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                for h in hits(json.loads(line), groups, groups):   # 読みの語は全部数える
                    for r, w in h:
                        cnt[r][w] += 1
        print(p, sum(sum(c.values()) for c in cnt.values()), file=sys.stderr, flush=True)
    json.dump({"pairs": [os.path.basename(p) for p in a.pairs], "files": len(a.files),
               "groups": {r: sorted(ws) for r, ws in groups.items()}, "counts": cnt,
               "no_holdout": sorted(keep)},
              open(a.out, "w", encoding="utf-8"), ensure_ascii=False)


def held(r, seed, frac):
    return int(hashlib.md5(f"{seed}:{r}".encode()).hexdigest(), 16) % 10000 < frac * 10000


def plan(a):
    d = json.load(open(a.counts, encoding="utf-8"))
    pair = {r: sum(v for w, v in c.items() if w in set(d["groups"][r])) for r, c in d["counts"].items()}
    allr = {r: sum(c.values()) for r, c in d["counts"].items()}
    whole = sorted(r for r in allr if allr[r] and pair[r] / allr[r] >= a.min_share)
    n = {r: (allr[r] if r in set(whole) else pair[r]) for r in allr if pair[r]}
    # 東京堂などの組を含む読みは全部学習用(残さない)。残すのは取り違えだけから来た読み
    hold = sorted(r for r in n if r not in set(d.get("no_holdout", ())) and held(r, a.seed, a.holdout))
    use = {r: v for r, v in n.items() if r not in set(hold)}
    ws = set(whole)
    mx = {r: (a.max_rep if r in ws else 1.0) for r in use}
    got = lambda c: sum(min(v * mx[r], c) for r, v in use.items())
    if a.per_group:
        lo = a.per_group
    else:
        lo, hi = 1, int(max(v * mx[r] for r, v in use.items()))
        while lo < hi:                                 # 量 C: 足す量の合計が target になる最小の値
            c = (lo + hi) // 2
            if got(c) < a.target:
                lo = c + 1
            else:
                hi = c
    rate = {r: min(mx[r], lo / v) for r, v in use.items()}
    short = {r: lo - v * rate[r] for r, v in use.items() if v * rate[r] < lo - 0.5}   # 浮動小数の誤差で足りない扱いにしない
    plan = {"cap": lo, "target": a.target, "expected": got(lo), "min_share": a.min_share, "max_rep": a.max_rep,
            "whole": [r for r in whole if r in use], "short": short,
            "holdout": hold, "holdout_frac": a.holdout, "seed": a.seed, "rate": rate,
            "groups": {r: d["groups"][r] for r in use}, "pairs": d["pairs"]}
    json.dump(plan, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps({k: plan[k] for k in ("cap", "expected")} | {"use": len(use), "holdout": len(hold),
                      "whole": len(plan["whole"]), "short_groups": len(short), "shortfall": sum(short.values())}),
          file=sys.stderr)


def topup(a):
    """掘った文書(mine_select.py → 読み付け → Cajal 段)で、本体の plan の足りない読みを埋める plan を作る。
    足りない読みだけを、掘った文書での出現の割合 min(max_rep, 足りない量 / 出現) で読みごと抜く(読みの中の比率はそのまま)。"""
    p = json.load(open(a.plan, encoding="utf-8"))
    d = json.load(open(a.counts, encoding="utf-8"))
    short = {r: v for r, v in p["short"].items() if v >= 1}
    m = {r: sum(d["counts"].get(r, {}).values()) for r in short}
    rate = {r: min(a.max_rep, short[r] / m[r]) for r in short if m[r]}
    got = {r: m[r] * rate[r] for r in rate}
    left = {r: short[r] - got.get(r, 0) for r in short if short[r] - got.get(r, 0) >= 1}
    out = {"cap": p["cap"], "max_rep": a.max_rep, "whole": sorted(rate), "short": left, "holdout": p["holdout"],
           "seed": p["seed"], "rate": rate, "groups": {r: p["groups"][r] for r in rate}, "pairs": p["pairs"],
           "topup_of": os.path.basename(a.plan), "mined": m}
    json.dump(out, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps({"short_groups": len(short), "shortfall": sum(short.values()), "filled": sum(got.values()),
                      "full": sum(1 for r in short if r not in left), "still_short": len(left)}), file=sys.stderr)


def build(a):
    p = json.load(open(a.plan, encoding="utf-8"))
    groups, rate, whole = {r: set(ws) for r, ws in p["groups"].items()}, p["rate"], set(p["whole"])
    os.makedirs(a.out, exist_ok=True)
    outs = [gzip.open(os.path.join(a.out, f"boost-{k:04d}.jsonl.gz"), "wt", encoding="utf-8") for k in range(a.files)]
    sizes, stats = [0] * a.files, collections.Counter()
    for path in a.files_in:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                doc = json.loads(line)
                hs = hits(doc, groups, whole)
                # 文ごとの乱数は文書 id と文の番号から決める(作り直しても同じ文が選ばれる)
                rep = [0] * len(hs)
                must = [None] * len(hs)
                for i, h in enumerate(hs):
                    if not h:
                        continue
                    q = max(rate[r] for r, _ in h)
                    u = int(hashlib.md5(f"{p['seed']}:{doc['doc']}:{i}".encode()).hexdigest()[:8], 16) / 2 ** 32
                    k = int(q) + (u < q - int(q))           # 同じ文は高々 max_rep 回
                    if k:
                        rep[i], must[i] = k, [[w, r] for r, w in sorted(h)]
                        stats["sents"] += k
                        stats["words"] += k * len(h)
                        stats["pair_sents"] += k * any(w in groups[r] for r, w in h)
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
    q.add_argument("--per-group", type=int, default=0); q.add_argument("--min-share", type=float, default=0.0); q.add_argument("--max-rep", type=float, default=2.0)
    t = sub.add_parser("topup"); t.add_argument("plan"); t.add_argument("counts"); t.add_argument("out")
    t.add_argument("--max-rep", type=float, default=2.0)
    b = sub.add_parser("build"); b.add_argument("plan"); b.add_argument("out"); b.add_argument("files_in", nargs="+"); b.add_argument("--files", type=int, default=30)
    a = ap.parse_args()
    {"count": count, "plan": plan, "topup": topup, "build": build}[a.cmd](a)

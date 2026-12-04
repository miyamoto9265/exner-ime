"""同音異義語の「少ない側」の語を含む文を、学習で多めに引くための重みを付ける。

  1) 数える:  python homophone.py count  out_counts.json  data1.jsonl.gz [data2 ...]  --mozc-dir DIR
  2) 付ける:  python homophone.py apply  counts.json  in.jsonl.gz  out.jsonl.gz  [--max-rep 4 --budget 0.15]

同音の組 = 同じ読みに対して、Mozc 辞書にもその読みで載っている漢字入りの表記が 2 つ以上あるもの(語の単位は build_data.py の出力のまま)。
組の中で 1 位でない語(少ない側)を含む文に rep(繰り返す回数、1〜max-rep)を付ける。出現回数 n の語の rep は sqrt(F / n) を 1〜max-rep に丸めたもので、
F は「繰り返しで増える例が全体の budget 以下」になるように数えた結果から決める。文の rep は、その文の語の rep の最大値。
学習側(train_werni.py の Stream)は doc["rep"][i] 回その文から例を作る(切り方と文脈は毎回引き直す)。
"""
import argparse, collections, gzip, json, math, re, sys

KAN = re.compile(r"[一-鿿々]")

def words(doc):
    for i, (s, r) in enumerate(doc["sents"]):
        if not r: continue
        sw, rw = s.split("|"), r.split("|")
        if len(sw) != len(rw): continue
        yield i, [(a, b) for a, b in zip(sw, rw) if b and KAN.search(a)]

def count(a):
    sys.path.insert(0, __file__.rsplit("/", 1)[0])
    import lattice
    moz = lattice.load_mozc(a.mozc_dir)
    cnt, ns = collections.defaultdict(collections.Counter), 0
    for p in a.files:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                for _, ws in words(json.loads(line)):
                    ns += 1
                    for s, r in ws: cnt[r][s] += 1
    sets = {}
    for r, c in cnt.items():
        fs = {s: n for s, n in c.items() if r in moz.get(s, {})}
        if len(fs) >= 2: sets[r] = fs
    json.dump({"sents": ns, "sets": sets}, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print(json.dumps({"sents": ns, "sets": len(sets), "words": sum(map(len, sets.values()))}), file=sys.stderr)

def minor(sets):
    """(読み, 表記) → 出現回数。少ない側だけ。"""
    m = {}
    for r, fs in sets.items():
        top = max(fs.values())
        for s, n in fs.items():
            if n < top: m[(r, s)] = n
    return m

def rep_of(n, F, max_rep): return min(max_rep, max(1.0, math.sqrt(F / n)))

def apply(a):
    d = json.load(open(a.counts, encoding="utf-8")); m = minor(d["sets"])
    docs = [json.loads(l) for l in gzip.open(a.src, "rt", encoding="utf-8")]
    sw = []                                           # 文ごとに、少ない側の語の出現回数の最小値(無ければ None)
    for doc in docs:
        row = [None] * len(doc["sents"])
        for i, ws in words(doc):
            ns = [m[(r, s)] for s, r in ws if (r, s) in m]
            row[i] = min(ns) if ns else 0
        sw.append(row)
    flat = [x for row in sw for x in row if x is not None]
    def extra(F): return sum(rep_of(n, F, a.max_rep) - 1 for n in flat if n) / max(1, len(flat))
    lo, hi = 1.0, 1e9                                 # 増える割合が budget になる F を二分探索
    for _ in range(60):
        mid = math.sqrt(lo * hi)
        if extra(mid) > a.budget: hi = mid
        else: lo = mid
    F = a.floor or lo
    with gzip.open(a.dst, "wt", encoding="utf-8", compresslevel=5) as o:
        for doc, row in zip(docs, sw):
            doc["rep"] = [round(rep_of(n, F, a.max_rep), 2) if n else 1 for n in row]
            o.write(json.dumps(doc, ensure_ascii=False) + "\n")
    hit = sum(1 for n in flat if n and rep_of(n, F, a.max_rep) > 1)
    print(json.dumps({"sents": len(flat), "floor": round(F, 1), "boosted": hit, "extra": round(extra(F), 4)}), file=sys.stderr)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("count"); c.add_argument("out"); c.add_argument("files", nargs="+"); c.add_argument("--mozc-dir", required=True)
    p = sub.add_parser("apply"); p.add_argument("counts"); p.add_argument("src"); p.add_argument("dst")
    p.add_argument("--max-rep", type=float, default=4.0); p.add_argument("--budget", type=float, default=0.15)
    p.add_argument("--floor", type=float, default=0.0, help="F を直接指定する(シャード間でそろえるとき)")
    a = ap.parse_args()
    count(a) if a.cmd == "count" else apply(a)

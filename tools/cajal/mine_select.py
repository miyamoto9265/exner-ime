"""足りない同音異義語の組の文を、Dejerine の使わなかった文書(pool の残り)から抜き出す。

pair_boost.py plan の "short"(8,000 文に足りない読み)の読みを、MeCab(make_gen_data.tokens、読み付けの元と同じ)の
読みに含む文を探し、その文と前の --ctx 文を小さな文書にして、Dejerine と同じ列の parquet に書き出す。
この parquet に tools/make_alpha_data.py(読み付け)と Cajal 段をかけ、pair_boost.py で組の文のファイルにする。
- 文の区切りは make_alpha_data の v3 と同じ(SENTENCE_V3)。小さな文書の本文は文を改行でつなぐので、読み付けで同じ文に切れる
- 文書 id は 元の id#最初の文の番号(読み付けの乱数は文書 id から決まるので、作り直しても同じになる)
- 先に表記の文字列で絞ってから MeCab にかける(表記は counts.json の、その読みで出た表記すべて)

  python tools/cajal/mine_select.py plan.json counts.json out_dir pool-rest-*.parquet [--ctx 2] [--workers N]
"""
import argparse, collections, json, os, re, sys
from multiprocessing import Pool

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SENTENCE_V3 = re.compile(r"[^。！？\n]+(?:[。！？]+|$)", re.M)   # make_alpha_data.py と同じ

_A = _short = _ctx = None


def _init(short, surfaces, ctx):
    global _A, _short, _ctx
    import ahocorasick
    import make_gen_data
    make_gen_data._init()
    _A = ahocorasick.Automaton()
    for w in surfaces:
        _A.add_word(w, w)
    _A.make_automaton()
    _short, _ctx = set(short), ctx


def _job(args):
    import make_gen_data
    path, rg, out = args
    t = pq.ParquetFile(path).read_row_group(rg)
    cols = t.column_names
    rows = collections.defaultdict(list)
    st = collections.Counter()
    hit = collections.Counter()
    for d in t.to_pylist():
        sents = [s.strip() for s in SENTENCE_V3.findall(d["text"] or "")]
        sents = [s for s in sents if s]
        st["docs"] += 1
        st["sents"] += len(sents)
        mark = []
        for i, s in enumerate(sents):
            if next(_A.iter(s), None) is None:
                continue
            st["cand"] += 1
            toks = make_gen_data.tokens(s)
            rs = {r for _, r in toks or () if r in _short}
            if rs:
                mark.append(i)
                hit.update(rs)
        if not mark:
            continue
        keep = sorted({j for i in mark for j in range(max(0, i - _ctx), i + 1)})
        runs, cur = [], [keep[0]]
        for j in keep[1:]:
            if j == cur[-1] + 1:
                cur.append(j)
            else:
                runs.append(cur); cur = [j]
        runs.append(cur)
        for run in runs:
            text = "\n".join(sents[j] for j in run)
            x = dict(d, id=f"{d['id']}#{run[0]}", text=text)
            if "chars" in x:
                x["chars"] = len(text)
            for c in cols:
                rows[c].append(x[c])
            st["mini_docs"] += 1
            st["mini_sents"] += len(run)
            st["chars"] += len(text)
        st["hit_sents"] += len(mark)
    if rows["id"]:
        pq.write_table(pa.table({c: pa.array(rows[c], type=t.schema.field(c).type) for c in cols}), out)
    return dict(st), dict(hit)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan"); ap.add_argument("counts"); ap.add_argument("out"); ap.add_argument("files", nargs="+")
    ap.add_argument("--ctx", type=int, default=2, help="抜き出す文の前に付ける文の数(学習の文脈は 64 字まで)")
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    a = ap.parse_args()
    short = sorted(r for r, v in json.load(open(a.plan, encoding="utf-8"))["short"].items() if v >= 1)  # 浮動小数の誤差の読みは除く
    counts = json.load(open(a.counts, encoding="utf-8"))["counts"]
    surfaces = sorted({w for r in short for w in counts.get(r, {})})
    print(f"足りない読み {len(short)}、表記 {len(surfaces)}", file=sys.stderr, flush=True)
    os.makedirs(a.out, exist_ok=True)
    jobs = []
    for f in a.files:
        b = os.path.basename(f).rsplit(".", 1)[0]
        for rg in range(pq.ParquetFile(f).metadata.num_row_groups):
            jobs.append((f, rg, os.path.join(a.out, f"{b}-rg{rg:04d}.parquet")))
    tot, hit = collections.Counter(), collections.Counter()
    with Pool(a.workers, initializer=_init, initargs=(short, surfaces, a.ctx)) as p:
        for k, (st, h) in enumerate(p.imap_unordered(_job, jobs)):
            tot.update(st); hit.update(h)
            if k % 50 == 0:
                print(k, "/", len(jobs), dict(tot), file=sys.stderr, flush=True)
    json.dump({"total": tot, "hit": hit, "short": len(short), "surfaces": len(surfaces), "ctx": a.ctx},
              open(os.path.join(a.out, "MINE.json"), "w", encoding="utf-8"), ensure_ascii=False)
    print("合計", dict(tot), file=sys.stderr)


if __name__ == "__main__":
    main()

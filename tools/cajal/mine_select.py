"""足りない同音異義語の組の文を、Dejerine の使わなかった文書(pool の残り)から抜き出す。

pair_boost.py plan の "short"(8,000 文に足りない読み)の読みを、MeCab(make_gen_data.tokens、読み付けの元と同じ)の
読みに含む文を探し、その文と前の --ctx 文を小さな文書にして、Dejerine と同じ列の parquet に書き出す。
この parquet に tools/make_alpha_data.py(読み付け)と Cajal 段をかけ、pair_boost.py で組の文のファイルにする。
- 文の区切りは make_alpha_data の v3 と同じ(SENTENCE_V3)。小さな文書の本文は文を改行でつなぐので、読み付けで同じ文に切れる
- 文書 id は 元の id#最初の文の番号(読み付けの乱数は文書 id から決まるので、作り直しても同じになる)
- 先に表記の文字列で絞ってから MeCab にかける(表記は counts.json の、その読みで出た表記すべて)

- 生の Web(FineWeb-2 の HF 版など、source・license の列が無いもの)は --source-name・--license を付ける。出力の列は
  id, text, source, license, url, chars にそろえる(出典をまたいで 1 つにまとめられるように)
- --ban: 評価データの文字 13-gram の鍵(1 行 1 鍵、gzip 可)。鍵を含む文は使わない(抜き出しにも文脈にも入れない)。
  Dejerine を通っていない生の Web で、評価データを学習に入れないため

  python tools/cajal/mine_select.py plan.json counts.json out_dir pool-rest-*.parquet [--ctx 2] [--workers N]
  python tools/cajal/mine_select.py plan.json counts.json out_dir 000_00000.parquet --source-name fineweb2hf
      --license ODC-BY-1.0 --ban eval-13grams-v3.txt.gz
"""
import argparse, collections, glob, gzip, json, os, re, sys, time, unicodedata
from multiprocessing import Pool

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SENTENCE_V3 = re.compile(r"[^。！？\n]+(?:[。！？]+|$)", re.M)   # make_alpha_data.py と同じ

_A = _short = _ctx = _ban = _src = None
COLS = ("id", "text", "source", "license", "url", "chars")
NGRAM = 13


INVISIBLE = re.compile("[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u200b-\u200c\u200e\u200f\u2060\ufeff]")


def banned(s):
    """Dejerine v3 の照合と同じ: NFC・見えない文字を消す(dejerine/text.py normalize)→ 空白を全部除く → 13 文字の窓。"""
    t = "".join(INVISIBLE.sub("", unicodedata.normalize("NFC", s)).split())
    return any(t[i:i + NGRAM] in _ban for i in range(len(t) - NGRAM + 1))


def _init(short, surfaces, ctx, ban_path=None, src=None):
    global _A, _short, _ctx, _ban, _src
    import ahocorasick
    import make_gen_data
    make_gen_data._init()
    _A = ahocorasick.Automaton()
    for w in surfaces:
        _A.add_word(w, w)
    _A.make_automaton()
    _short, _ctx, _src = set(short), ctx, src
    _ban = set()
    if ban_path:
        with (gzip.open if ban_path.endswith(".gz") else open)(ban_path, "rt", encoding="utf-8") as f:
            _ban = {x.rstrip("\n") for x in f if x.strip()}


def _job(args):
    import make_gen_data
    path, rg, out = args
    t = pq.ParquetFile(path).read_row_group(rg)
    rows = collections.defaultdict(list)
    st = collections.Counter()
    hit = collections.Counter()
    for d in t.to_pylist():
        sents = [s.strip() for s in SENTENCE_V3.findall(d["text"] or "")]
        sents = [s for s in sents if s]
        if _ban:
            n = len(sents)
            sents = [s for s in sents if not banned(s)]
            st["banned"] += n - len(sents)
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
            x = {"id": f"{d['id']}#{run[0]}", "text": text, "source": d.get("source") or _src[0],
                 "license": d.get("license") or _src[1], "url": d.get("url") or "", "chars": len(text)}
            for c in COLS:
                rows[c].append(x[c])
            st["mini_docs"] += 1
            st["mini_sents"] += len(run)
            st["chars"] += len(text)
        st["hit_sents"] += len(mark)
    if rows["id"]:
        pq.write_table(pa.table({c: pa.array(rows[c], type=pa.int64() if c == "chars" else pa.string()) for c in COLS}), out)
    return dict(st), dict(hit)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan"); ap.add_argument("counts"); ap.add_argument("out"); ap.add_argument("files", nargs="+")
    ap.add_argument("--ctx", type=int, default=2, help="抜き出す文の前に付ける文の数(学習の文脈は 64 字まで)")
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    ap.add_argument("--source-name", default="", help="source の列が無いファイルの出典名(例 fineweb2hf)")
    ap.add_argument("--license", default="", help="license の列が無いファイルのライセンス")
    ap.add_argument("--ban", default="", help="評価データの 13-gram の鍵のファイル(1 行 1 鍵)")
    ap.add_argument("--need", default="", help="読み → まだ要る文の数(mine_driver.py が書く)。0 の読みは探さない")
    a = ap.parse_args()
    short = sorted(r for r, v in json.load(open(a.plan, encoding="utf-8"))["short"].items() if v >= 1)  # 浮動小数の誤差の読みは除く
    if a.need:  # mine_driver.py: まだ足りない読みだけを探す
        need = json.load(open(a.need, encoding="utf-8"))
        short = [r for r in short if need.get(r, 0) > 0]
    counts = json.load(open(a.counts, encoding="utf-8"))["counts"]
    surfaces = sorted({w for r in short for w in counts.get(r, {})})
    print(f"足りない読み {len(short)}、表記 {len(surfaces)}", file=sys.stderr, flush=True)
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    jobs = []
    for f in a.files:
        b = os.path.basename(f).rsplit(".", 1)[0]
        md = pq.ParquetFile(f).metadata
        if md.num_row_groups < 4 * a.workers and md.num_rows > 20000:
            # 行グループが少ないと並列にならないので、細かい行グループに書き直してから掘る
            f2 = os.path.join(a.out, f"_split-{b}.parquet")
            pq.write_table(pq.read_table(f), f2, row_group_size=max(1000, -(-md.num_rows // (4 * a.workers))))
            f = f2
        for rg in range(pq.ParquetFile(f).metadata.num_row_groups):
            jobs.append((f, rg, os.path.join(a.out, f"{b}-rg{rg:04d}.parquet")))
    print(f"jobs {len(jobs)} ready {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
    tot, hit = collections.Counter(), collections.Counter()
    with Pool(a.workers, initializer=_init, initargs=(short, surfaces, a.ctx, a.ban, (a.source_name, a.license))) as p:
        for k, (st, h) in enumerate(p.imap_unordered(_job, jobs)):
            tot.update(st); hit.update(h)
            if k % 50 == 0 or k + 1 == len(jobs):
                print(f"{k + 1} / {len(jobs)} {time.time() - t0:.0f}s load {os.getloadavg()[0]:.1f}", dict(tot), file=sys.stderr, flush=True)
    for f in glob.glob(os.path.join(a.out, "_split-*.parquet")):
        os.remove(f)
    json.dump({"total": tot, "hit": hit, "short": len(short), "surfaces": len(surfaces), "ctx": a.ctx,
               "files": [os.path.basename(f) for f in a.files], "ban": os.path.basename(a.ban)},
              open(os.path.join(a.out, "MINE.json"), "w", encoding="utf-8"), ensure_ascii=False)
    print("合計", dict(tot), file=sys.stderr)


if __name__ == "__main__":
    main()

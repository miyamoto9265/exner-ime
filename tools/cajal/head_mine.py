"""補正の頭の用例集め: 同音異義語辞書の語の出現を 1 ファイルから数え、(読み, 語) ごとに用例を貯水池サンプリングで残す。
辞書は [{"read", "a", "b"}, ...](homophone_dict_v1.4.json)。読みごとの候補は組の両側の語の和集合。
出力 pkl: (occ: (読み, 語) → [(文脈, 区切りの読み, 始, 終, 語)], cnt: (読み, 語) → 出現数)
使い方: python tools/cajal/head_mine.py <dict.json> <in.jsonl.gz> <cap> <out.pkl> [--max-docs N]"""
import argparse, collections, gzip, json, os, pickle, random, re, sys, time, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scan_errors import chunks  # noqa: E402


def load_want(path):
    want = collections.defaultdict(set)
    for x in json.load(open(path, encoding="utf-8")):
        want[x["read"]] |= {x["a"], x["b"]}
    return want


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dict"); ap.add_argument("inp"); ap.add_argument("cap", type=int); ap.add_argument("out")
    ap.add_argument("--max-docs", type=int, default=0)
    a = ap.parse_args()
    want = load_want(a.dict)
    words = {w for ws in want.values() for w in ws}
    rx = re.compile("|".join(sorted(map(re.escape, words), key=len, reverse=True)))
    occ = collections.defaultdict(list); cnt = collections.Counter()
    rnd = random.Random(zlib.crc32(os.path.basename(a.inp).encode()))
    t0, di = time.time(), 0
    with gzip.open(a.inp, "rt", encoding="utf-8") as f:
        for di, line in enumerate(f, 1):
            if a.max_docs and di > a.max_docs:
                break
            if not rx.search(line):
                continue
            doc = json.loads(line)
            for c, sw, rw in chunks(doc, 20, 64):
                p = 0
                for w, r in zip(sw, rw):
                    if r in want and w in want[r]:
                        k = (r, w); cnt[k] += 1; L = occ[k]
                        rec = (c, "".join(rw), p, p + len(r), w)
                        if len(L) < a.cap:
                            L.append(rec)
                        else:
                            j = rnd.randrange(cnt[k])
                            if j < a.cap:
                                L[j] = rec
                    p += len(r)
    pickle.dump((dict(occ), dict(cnt)), open(a.out, "wb"))
    print(a.inp, "文書", di, "語", len(occ), "例", sum(len(v) for v in occ.values()), "出現", sum(cnt.values()),
          round(time.time() - t0), "秒", flush=True)


if __name__ == "__main__":
    main()

"""Cajal 形式のデータに「難しい語」の印を付ける（学習で、難しい語を含む例を多く選ぶため）。

  python tools/cajal/hard_mark.py HARD.tsv IN.jsonl.gz OUT.jsonl.gz [--min-rate 0.03] [--known WORDS.tsv] [--drop-src aozora]

- HARD.tsv: 読み・表記・回数・取り違え・率（scan_errors.py の走査から作った表。好みの組と書き方違いは除いてある）。
- 各文書に doc["hard"] = 文ごとの [[表記, 読み], ...]（率が min-rate 以上の語）を足す。
- --known を渡すと、その表（走査で 1 回以上出た語: 読み・表記）に無い漢字入りの語も難しい語にする。
- --drop-src の出典の文書は出力しない。
学習側は train_werni.py --easy-keep Q（難しい語が変換範囲に入らない例を Q の割合だけ使う）。
"""
import argparse, gzip, json, re

KAN = re.compile(r"[一-鿿々]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("hard"); ap.add_argument("src"); ap.add_argument("out")
    ap.add_argument("--min-rate", type=float, default=0.03)
    ap.add_argument("--known", default="")
    ap.add_argument("--drop-src", default="")
    a = ap.parse_args()
    hard = set()
    for n, line in enumerate(open(a.hard, encoding="utf-8")):
        f = line.rstrip("\n").split("\t")
        if n and float(f[4]) >= a.min_rate:
            hard.add((f[1], f[0]))
    known = None
    if a.known:
        known = {tuple(l.rstrip("\n").split("\t")[1::-1]) for l in open(a.known, encoding="utf-8")}
    drop = set(filter(None, a.drop_src.split(",")))
    st = {"docs": 0, "dropped": 0, "sents": 0, "hard_sents": 0, "words": 0, "hard_words": 0, "unknown_words": 0}
    with gzip.open(a.src, "rt", encoding="utf-8") as f, gzip.open(a.out, "wt", encoding="utf-8", compresslevel=5) as o:
        for line in f:
            d = json.loads(line)
            if d.get("src") in drop:
                st["dropped"] += 1
                continue
            hs = []
            for s, r in d["sents"]:
                h = []
                if r:
                    sw, rw = s.split("|"), r.split("|")
                    if len(sw) == len(rw):
                        st["sents"] += 1
                        for w, y in zip(sw, rw):
                            st["words"] += 1
                            if (w, y) in hard:
                                h.append([w, y]); st["hard_words"] += 1
                            elif known is not None and (w, y) not in known and KAN.search(w):
                                h.append([w, y]); st["unknown_words"] += 1
                        st["hard_sents"] += bool(h)
                hs.append(h)
            d["hard"] = hs
            d.pop("rep", None)
            st["docs"] += 1
            o.write(json.dumps(d, ensure_ascii=False) + "\n")
    print(json.dumps(st))


if __name__ == "__main__":
    main()

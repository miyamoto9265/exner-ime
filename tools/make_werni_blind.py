"""Werni が学習で一度も見ていない「読み→表記」の組(見えていない組)の一覧を作る。

学習データの読みは MeCab(UniDic)が語ごとに 1 つ付けたものなので、実際によく打つ読みが学習に一度も出ない語がある
(日本 は にっぽん だけで にほん が無い、日曜日 は にちようひ、お母さん は おかーさん、など)。モデルはその読みでは
かなのままを選ぶように育ってしまう。本体(src/exner/werni.py)は、この一覧にある辺の点数をモデルに任せず、
同じ区間のほかの道筋と同じ点数にして Mozc のコストで決める。

作り方: 学習データ(train-*.jsonl.gz の sents。表記と読みを語ごとに | で区切ったもの)から、語を 1〜4 個つないだ
(表記, 読み) の回数を数える。Mozc の辞書の (読み, 表記) のうち、表記は学習に --min-total 回以上出るのに、
その読みでは 1 回も出ない(か、--max-ratio 未満の)ものを書き出す。表記がかなだけのものは対象外。

使い方: python tools/make_werni_blind.py --data <train-*.jsonl.gz ...> --out models/werni/blind.json [--limit 1500000]
"""
import argparse
import collections
import gzip
import json

MAX_WORDS, MAX_CHARS = 4, 10


def is_kana(s):
    return all("ぁ" <= c <= "ゖ" or "ァ" <= c <= "ヺ" or c in "ー・" for c in s)


def load_pairs(paths):
    """Mozc の辞書のテキスト(読み\\t左 id\\t右 id\\tコスト\\t表記)から {表記: {読み}}。"""
    out = collections.defaultdict(set)
    for p in paths:
        with open(p, encoding="utf-8") as f:
            for line in f:
                c = line.rstrip("\n").split("\t")
                if len(c) >= 5 and not is_kana(c[4]):
                    out[c[4]].add(c[0])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", nargs="+", required=True)
    ap.add_argument("--dict", nargs="+", required=True, help="Mozc の辞書のテキスト(dictionary00.txt など)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=1_500_000, help="数える文の数")
    ap.add_argument("--min-total", type=int, default=30)
    ap.add_argument("--max-ratio", type=float, default=0.0, help="その読みの割合がこれ以下なら見えていないとみなす")
    args = ap.parse_args()
    pairs = load_pairs(args.dict)
    counts = collections.defaultdict(collections.Counter)
    n = 0
    for path in args.data:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                for surf, read in json.loads(line)["sents"]:
                    if not read:
                        continue
                    ws, rs = surf.split("|"), read.split("|")
                    if len(ws) != len(rs):
                        continue
                    n += 1
                    for i in range(len(ws)):
                        s = r = ""
                        for j in range(i, min(i + MAX_WORDS, len(ws))):
                            s += ws[j]
                            r += rs[j]
                            if len(s) > MAX_CHARS:
                                break
                            if s in pairs:
                                counts[s][r] += 1
                if n >= args.limit:
                    break
        if n >= args.limit:
            break
    blind = collections.defaultdict(list)
    for s, readings in pairs.items():
        c = counts.get(s)
        total = sum(c.values()) if c else 0
        if total < args.min_total:
            continue
        for r in readings:
            if c[r] <= args.max_ratio * total:
                blind[r].append(s)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({r: sorted(v) for r, v in sorted(blind.items())}, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{n} 文を数えた。見えていない組 {sum(map(len, blind.values()))} 個(読み {len(blind)} 種)→ {args.out}")


if __name__ == "__main__":
    main()

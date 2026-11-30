"""MCK-Bench の種(同じ読みの語の組)を Mozc の OSS 辞書から作る。

JWTD(Wikipedia の誤変換)の種は百科事典寄りなので、会話・メールなどでよく使う語の同音の組をここで足す。
Mozc の dictionary_oss(BSD-3。語彙は IPAdic 由来)の dictionary0*.txt と id.def を読む。
同じ読みで表記の違う内容語の組を作り、両方のコストが低い(よく使う)組を残す。
固有名詞・語の切れ端・語彙素が同じ組(表記ゆれ)は make_seeds.py と同じ分類で印を付ける。

使い方: python tools/mck/make_mozc_seeds.py <dictionary_oss のフォルダー> [--out data/mck/seeds_mozc.jsonl] [--max-cost 6000]
出力(1行1組): {"a", "b", "reading", "cost_a", "cost_b", "pos", "type", "source"}
"""
import argparse
import collections
import glob
import hashlib
import itertools
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from make_seeds import Classifier, sha256  # noqa: E402

CONTENT = ("名詞,一般", "名詞,サ変接続", "名詞,形容動詞語幹", "名詞,副詞可能", "動詞,自立", "形容詞,自立", "副詞,一般")
KANJI = re.compile(r"[一-龯々]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dic_dir")
    ap.add_argument("--out", default=os.path.join("data", "mck", "seeds_mozc.jsonl"))
    ap.add_argument("--max-cost", type=int, default=6000, help="これよりコストの高い(まれな)語は使わない")
    args = ap.parse_args()

    pos = {}
    with open(os.path.join(args.dic_dir, "id.def"), encoding="utf-8") as f:
        for line in f:
            i, p = line.rstrip("\n").split(" ", 1)
            pos[int(i)] = p
    files = sorted(glob.glob(os.path.join(args.dic_dir, "dictionary0*.txt")))
    best = {}  # (読み, 表記) → (コスト, 品詞)
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                reading, lid, _, cost, surface = line.rstrip("\n").split("\t")[:5]
                p = pos[int(lid)]
                if not p.startswith(CONTENT) or not KANJI.search(surface):
                    continue
                if p.startswith(("動詞", "形容詞")) and ",基本形" not in p:
                    continue  # 活用形ごとに組ができると同じ組が何度も出るので、基本形だけにする
                cost = int(cost)
                if cost > args.max_cost:
                    continue
                k = (reading, surface)
                if k not in best or cost < best[k][0]:
                    best[k] = (cost, ",".join(p.split(",")[:2]))
    by_reading = collections.defaultdict(list)
    for (reading, surface), (cost, p) in best.items():
        by_reading[reading].append((surface, cost, p))

    c = Classifier()
    rows = []
    for reading, ws in by_reading.items():
        if len(ws) < 2 or len(reading) < 2:
            continue
        for (a, ca, pa), (b, cb, pb) in itertools.combinations(sorted(ws), 2):
            if pa.split(",")[0] != pb.split(",")[0]:
                continue  # 品詞の大分類が違う組は取り違えにくい
            if KANJI.findall(a) == KANJI.findall(b) or set(a) <= set(b) or set(b) <= set(a):
                continue  # 送り仮名だけの違い(行う/行なう)や、片方が他方を含む組(少ない/少なき)は表記ゆれ
            rows.append({"a": a, "b": b, "reading": reading, "cost_a": ca, "cost_b": cb, "pos": pa,
                         "type": c.classify(a, b), "source": "Mozc dictionary_oss"})
    rows.sort(key=lambda r: max(r["cost_a"], r["cost_b"]))
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(args.out + ".meta.json", "w", encoding="utf-8") as f:
        json.dump({"source": {"name": "Mozc dictionary_oss", "license": "BSD-3-Clause (vocabulary from IPAdic)",
                              "files": {os.path.basename(p): sha256(p) for p in files + [os.path.join(args.dic_dir, "id.def")]}},
                   "max_cost": args.max_cost, "pairs": len(rows)}, f, ensure_ascii=False, indent=1)
    print(f"{len(rows)} 組 → {args.out}", dict(collections.Counter(r["type"] for r in rows)))


if __name__ == "__main__":
    main()

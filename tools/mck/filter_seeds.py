"""種の組を絞る: 両方の語の漢字がすべて常用漢字に入る組だけ残す。「々」と繰り返しの書き分けだけの組も外す。

常用漢字の一覧は KANJIDIC2(EDRDG, CC BY-SA 4.0)の grade 1〜8 から作る(2,136字)。
一覧そのものはベンチに含めず、絞り込みに使うだけ。
使い方: python tools/mck/filter_seeds.py seeds.jsonl joyo.txt --out seeds_joyo.jsonl
"""
import argparse
import json
import re
from collections import Counter

from make_seeds import sha256

KANJI = re.compile(r"[㐀-鿿豈-﫿]")


def expand_odoriji(w):
    out = []
    for ch in w:
        out.append(out[-1] if ch == "々" and out else ch)
    return "".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("seeds")
    ap.add_argument("joyo")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    joyo = set(open(args.joyo, encoding="utf-8").read().strip())
    stat = Counter()
    kept = []
    for s in map(json.loads, open(args.seeds, encoding="utf-8")):
        words = (s["a"], s["b"])
        if any(ch not in joyo for w in words for ch in KANJI.findall(w)):
            stat["常用外の漢字"] += 1
            continue
        if expand_odoriji(s["a"]) == expand_odoriji(s["b"]):
            stat["々の書き分けだけ"] += 1
            continue
        kept.append(s)
        stat["残した"] += 1
    with open(args.out, "w", encoding="utf-8") as f:
        for s in kept:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    meta = {"input": args.seeds, "input_sha256": sha256(args.seeds), "joyo": args.joyo,
            "joyo_sha256": sha256(args.joyo), "joyo_size": len(joyo),
            "joyo_source": "KANJIDIC2 (EDRDG) grade<=8", "stats": dict(stat),
            "by_type": dict(Counter(s.get("type") for s in kept)), "output_sha256": sha256(args.out)}
    json.dump(meta, open(args.out + ".meta.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(meta["stats"], ensure_ascii=False), json.dumps(meta["by_type"], ensure_ascii=False))


if __name__ == "__main__":
    main()

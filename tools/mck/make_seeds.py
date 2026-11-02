"""MCK-Bench の種(実際に誤変換された語の組)を JWTD v2 から作る。

JWTD v2(日本語Wikipedia入力誤りデータセット、京都大学、CC BY-SA 3.0)の
kanji-conversion_a(読みが同じ漢字の誤変換)の修正から、語の組だけを取り出す。
文は使わない。向きを問わず1組にまとめ、どちら向きに何回直されたかを残す。
両方向に多く直されている組(例: 製作/制作)は、文脈で決まる組の候補になる。

使い方: python tools/mck/make_seeds.py <jwtd_v2.0 のフォルダー> [--out data/mck/seeds.jsonl] [--min-count 3]
出力(1行1組): {"a", "b", "a_to_b", "b_to_a", "total", "source"}
"""
import argparse
import collections
import hashlib
import json
import os


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jwtd_dir")
    ap.add_argument("--out", default=os.path.join("data", "mck", "seeds.jsonl"))
    ap.add_argument("--min-count", type=int, default=3)
    args = ap.parse_args()

    files = [os.path.join(args.jwtd_dir, n) for n in ("train.jsonl", "test.jsonl")]
    directed = collections.Counter()
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                for d in json.loads(line).get("diffs", []):
                    if d["category"] == "kanji-conversion_a" and d["pre_str"] and d["post_str"]:
                        directed[(d["pre_str"], d["post_str"])] += 1

    pairs = {}
    for (pre, post), n in directed.items():
        a, b = sorted((pre, post))
        p = pairs.setdefault((a, b), {"a": a, "b": b, "a_to_b": 0, "b_to_a": 0})
        p["a_to_b" if pre == a else "b_to_a"] += n
    rows = [dict(p, total=p["a_to_b"] + p["b_to_a"]) for p in pairs.values()]
    rows = sorted((r for r in rows if r["total"] >= args.min_count), key=lambda r: -r["total"])

    source = {"name": "JWTD v2.0", "license": "CC BY-SA 3.0",
              "files": {os.path.basename(p): sha256(p) for p in files}}
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(dict(r, source="JWTD v2.0"), ensure_ascii=False) + "\n")
    with open(args.out + ".meta.json", "w", encoding="utf-8") as f:
        json.dump({"source": source, "min_count": args.min_count, "pairs": len(rows)}, f, ensure_ascii=False, indent=1)
    print(f"{len(rows)} 組 → {args.out}")


if __name__ == "__main__":
    main()

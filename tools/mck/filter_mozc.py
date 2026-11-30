"""Mozc が1位で正解する問題を外す(ユーザー決定 2026-11-03)。

公平さの注意: この選別は Mozc(と Mozc の辞書を土台にするシステム)に不利に働く。データセットカードに
「本物の Mozc <version> が1位で正解した問題は除いた」と明記し、Mozc の点は「作り方により 0」と扱う。
使い方: python tools/mck/filter_mozc.py items.jsonl --out kept.jsonl [--dropped dropped.jsonl]
"""
import argparse
import json


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("items")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dropped", default=None)
    args = ap.parse_args()
    items = [json.loads(l) for l in open(args.items, encoding="utf-8")]
    kept = [it for it in items if not it.get("mozc_real_top1_correct")]
    dropped = [it for it in items if it.get("mozc_real_top1_correct")]
    for it in kept:
        it["mozc_filter"] = {"version": it.get("mozc_real_version"), "kept": True}
    with open(args.out, "w", encoding="utf-8") as f:
        for it in kept:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    if args.dropped:
        with open(args.dropped, "w", encoding="utf-8") as f:
            for it in dropped:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
    print(f"{len(items)} 文中 Mozc 正解 {len(dropped)} 文を外し、{len(kept)} 文を残した")


if __name__ == "__main__":
    main()

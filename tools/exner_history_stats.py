"""Exner IME の変換の記録(src/exner/history.py)を集計する。出すのは数字だけ(文章は出さない)。

  python tools/exner_history_stats.py                      # %LOCALAPPDATA%\\Exner IME\\history を読む
  python tools/exner_history_stats.py --dir <フォルダー>
  python tools/exner_history_stats.py --misses misses.jsonl  # 変換ミスらしい文節を書き出す(評価データ作り用。個人データ)

変換ミスらしいもの: 表示の 1 位以外を選んだ文節、変換をやめてかなに戻した入力、文節の区切りを直した入力、
確定した直後に文書から消された・直された入力(次の入力の prev.intact が False)。
"""
import argparse
import collections
import glob
import json
import os

import numpy as np

DEFAULT = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Exner IME", "history")


def load(directory):
    recs = []
    for path in sorted(glob.glob(os.path.join(directory, "*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            recs += [json.loads(line) for line in f if line.strip()]
    return recs


def pct(xs):
    return f"{np.mean(xs) * 100:.1f}%" if len(xs) else "-"


def dist(name, xs):
    if not len(xs):
        print(f"| {name} | 0 |" + " - |" * 13)
        return
    a = np.array(xs, dtype=float)
    p = np.percentile(a, [10, 25, 50, 75, 90, 99])
    bins = [(1, 5), (6, 10), (11, 20), (21, 40), (41, 1e18)]
    share = [((a >= lo) & (a <= hi)).mean() * 100 for lo, hi in bins]
    print(f"| {name} | {len(a)} | {a.mean():.1f} | " + " | ".join(f"{v:g}" for v in p) + f" | {a.max():g} | "
          + " | ".join(f"{s:.0f}%" for s in share) + " |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=DEFAULT)
    ap.add_argument("--misses", help="変換ミスらしい文節を JSONL で書き出す先")
    args = ap.parse_args()
    recs = load(args.dir)
    if not recs:
        print("記録が無い:", args.dir)
        return
    times = sorted(r["time"] for r in recs)
    print(f"記録 {len(recs)} 件、{times[0]} 〜 {times[-1]}、{len({t[:10] for t in times})} 日")
    print("確定のしかた:", dict(collections.Counter(r["kind"] for r in recs)))
    print("アプリ(上位 10):", collections.Counter(r.get("app") or "?" for r in recs).most_common(10))

    conv = [r for r in recs if r["kind"] == "convert" and r.get("segments")]
    segs = [s for r in conv for s in r["segments"]]
    print()
    print("| 量 | 件数 | 平均 | p10 | p25 | p50 | p75 | p90 | p99 | 最大 | 1-5 | 6-10 | 11-20 | 21-40 | 41+ |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    dist("読み(変換して確定 1 回)", [sum(len(s["reading"]) for s in r["segments"]) for r in conv])
    dist("表記(変換して確定 1 回)", [len(r["text"]) for r in conv])
    dist("文節の数(同)", [len(r["segments"]) for r in conv])
    dist("読み(1 文節)", [len(s["reading"]) for s in segs])
    dist("かなのまま確定の長さ", [len(r["text"]) for r in recs if r["kind"] == "kana"])
    dist("文脈の長さ(使った分)", [len(r["context"]) for r in recs])
    dist("打ち始めから確定まで(秒)", [r["dur_ms"] / 1000 for r in conv])
    dist("キーの数(変換して確定 1 回)", [len(r["keys"]) for r in conv])

    print()
    print(f"文節 {len(segs)}: 1 位以外を選んだ {pct([s['idx'] != 0 for s in segs])}、"
          f"Mozc の 1 位と違う {pct([s['text'] != s['mozc_top'] for s in segs])}、"
          f"並べ替えで 1 位が変わった {pct([s['ai_moved'] for s in segs])}、覚えた変換 {pct([s['learned'] for s in segs])}")
    moved = [s for s in segs if s["ai_moved"]]
    print(f"並べ替えで 1 位が変わった文節 {len(moved)}: そのまま確定 {pct([s['idx'] == 0 for s in moved])}、"
          f"Mozc の 1 位に戻した {pct([s['text'] == s['mozc_top'] for s in moved])}")
    ranks = collections.Counter(min(s["idx"], 9) for s in segs)
    print("選んだ順位(0 始まり、9 は 9 以上):", dict(sorted(ranks.items())))
    print(f"変換して確定 {len(conv)}: どれかの文節で 1 位以外 {pct([any(s['idx'] for s in r['segments']) for r in conv])}、"
          f"区切りを直した {pct([r['resizes'] > 0 for r in conv])}、かなに戻した {pct([r['unconverts'] > 0 for r in conv])}、"
          f"自動の区切りのまま {pct([bool(r['convs']) and r['convs'][0]['segs'] == [s['reading'] for s in r['segments']] for r in conv])}")
    nxt = [r["prev"]["intact"] for r in recs if r.get("prev") and r["prev"]["intact"] is not None
           and r["prev"]["ago_ms"] < 60_000]
    print(f"確定の後 1 分以内の次の入力 {len(nxt)}: 前の確定が文書の末尾に残っていない {pct([not x for x in nxt])}")
    aft = [r["prev"]["after"] for r in recs if r.get("prev") and r["prev"].get("after") is not None]
    if aft:
        print(f"確定の後、次の入力までに BackSpace {pct([a['bs'] > 0 for a in aft])}、Delete {pct([a['del'] > 0 for a in aft])}、"
              f"Ctrl+Z {pct([a['undo'] > 0 for a in aft])}")
    cms = [c["cands_ms"] for r in recs for c in r["convs"] if c.get("cands_ms") is not None and not c["ready"]]
    ams = [c["ai_ms"] for r in recs for c in r["convs"] if c.get("ai_ms") is not None]
    ready = [c["ready"] for r in recs for c in r["convs"]]
    if cms:
        print(f"変換の待ち(ms、先読みが間に合わなかった分): 中央 {np.median(cms):.0f}、p95 {np.percentile(cms, 95):.0f}")
    if ams:
        print(f"並べ替え(ms): 中央 {np.median(ams):.0f}、p95 {np.percentile(ams, 95):.0f}")
    print(f"Space の時点で変換が済んでいた(先読み) {pct(ready)}")

    if args.misses:
        n = 0
        with open(args.misses, "w", encoding="utf-8") as f:
            by_next = {}
            for a, b in zip(recs, recs[1:]):
                if b.get("prev") and b["client"] == a["client"]:
                    after = b["prev"].get("after") or {}
                    if b["prev"]["intact"] is False or after.get("bs") or after.get("del") or after.get("undo"):
                        by_next[id(a)] = (b["doc"], after or None)
            for r in conv:
                why = []
                if any(s["idx"] for s in r["segments"]):
                    why.append("picked")
                if r["resizes"]:
                    why.append("resized")
                if r["unconverts"]:
                    why.append("unconverted")
                if id(r) in by_next:
                    why.append("edited_after")
                if why:
                    f.write(json.dumps({"why": why, "time": r["time"], "app": r.get("app"), "context": r["context"],
                                        "reading": "".join(s["reading"] for s in r["segments"]), "text": r["text"],
                                        "first": "".join(s["cands"][0] for s in r["segments"]),  # 表示の 1 位
                                        "segments": r["segments"], "doc_after": by_next.get(id(r), (None,))[0],
                                        "keys_after": by_next.get(id(r), (None, None))[1]},
                                       ensure_ascii=False) + "\n")
                    n += 1
        print(f"変換ミスらしい入力 {n} 件を書き出した")


if __name__ == "__main__":
    main()

"""Exner の変換の記録 (convlog) をまとめる。

    python tools/convlog_stats.py                      # %LOCALAPPDATA%\\Exner IME\\convlog の全部
    python tools/convlog_stats.py DIR_OR_FILE ...      # 場所を指定
    python tools/convlog_stats.py --mistakes out.jsonl # 変換ミスらしいものを書き出す(MCK・学習データの材料)

変換ミスらしいもの: 候補を選び直した文節がある / 確定後に Backspace・Delete・Ctrl+Z を押した /
次に打ち始めたとき、確定した文字がカーソルの直前に残っていない。
"""
import argparse
import collections
import glob
import json
import os
import statistics


def default_dir():
    base = os.environ.get("EXNER_HOME") or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                                       "Exner IME")
    return os.path.join(base, "convlog")


def load(paths):
    files = []
    for p in paths:
        files += sorted(glob.glob(os.path.join(p, "*.jsonl"))) if os.path.isdir(p) else [p]
    for path in files:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        pass


def fixed_after(r):
    a = r.get("after") or {}
    return a.get("bs", 0) + a.get("del", 0) + a.get("undo", 0) > 0 or a.get("kept") is False


def reselected(r):
    return any(s.get("rank", 0) != 0 for s in r.get("segs") or [])


def pct(n, d):
    return f"{n:,}/{d:,} ({100 * n / d:.1f}%)" if d else "0"


def histogram(values, edges):
    out, prev = [], 0
    for e in edges:
        out.append((f"{prev + 1}-{e}", sum(prev < v <= e for v in values)))
        prev = e
    out.append((f"{prev + 1}+", sum(v > prev for v in values)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--mistakes", help="変換ミスらしい確定を書き出す jsonl")
    args = ap.parse_args()
    recs = list(load(args.paths or [default_dir()]))
    kinds = collections.Counter(r.get("kind") for r in recs)
    commits = [r for r in recs if r.get("kind") not in (None, "abandon", "start", "model")]
    conv = [r for r in commits if r.get("segs")]
    print(f"件数 {len(recs):,}: " + ", ".join(f"{k} {v:,}" for k, v in kinds.most_common()))
    if not commits:
        return
    days = sorted({r["t"][:10] for r in commits if r.get("t")})
    print(f"期間 {days[0]} 〜 {days[-1]}（{len(days)} 日）")

    lens = [len(r.get("reading") or "") for r in conv]
    print("\n■ 1 回の変換の読みの長さ（字、変換した確定のみ）")
    print(f"  平均 {statistics.mean(lens):.1f} / 中央 {statistics.median(lens):.0f} / 最大 {max(lens)}")
    for q in (50, 75, 90, 95, 99):
        print(f"  {q}% 点 {sorted(lens)[min(len(lens) - 1, len(lens) * q // 100)]}")
    for label, n in histogram(lens, [2, 4, 8, 12, 16, 24, 32, 48]):
        print(f"  {label:>6} 字 {n:6,}")
    ctx = [len(r.get("ctx") or "") for r in conv]
    print(f"  前文脈 平均 {statistics.mean(ctx):.0f} 字、文書から読めた {pct(sum(r.get('ctx_src') == 'doc' for r in conv), len(conv))}")
    nseg = [len(r["segs"]) for r in conv]
    print(f"  文節数 平均 {statistics.mean(nseg):.2f}、区切り直し {pct(sum(len(r.get('convs', [])) > 1 for r in conv), len(conv))}")

    print("\n■ 選び方")
    segs = [s for r in conv for s in r["segs"]]
    ranks = collections.Counter(min(s.get("rank", 0), 9) for s in segs)
    print("  選んだ順位（文節）: " + ", ".join(f"{k + 1}{'+' if k == 9 else ''}位 {v:,}" for k, v in sorted(ranks.items())))
    print(f"  選び直した確定 {pct(sum(reselected(r) for r in conv), len(conv))}")
    moved = [s for s in segs if s.get("ai_moved")]
    print(f"  AI が 1 位を動かした文節 {pct(len(moved), len(segs))}、そのうち元の 1 位に戻された "
          f"{pct(sum(s.get('rank') != 0 and s.get('text') == s.get('mozc', [None])[0] for s in moved), len(moved))}")
    print(f"  確定後に手直し {pct(sum(fixed_after(r) for r in commits), len(commits))}")
    ms = [r["conv_ms"] for r in conv if r.get("conv_ms") is not None]
    ai = [r["ai_ms"] for r in conv if r.get("ai_ms") is not None]
    if ms:
        print(f"  変換 中央 {statistics.median(ms):.0f}ms" + (f"、AI 中央 {statistics.median(ai):.0f}ms" if ai else ""))

    print("\n■ アプリ別（確定数）")
    for app, n in collections.Counter(r.get("app") or "?" for r in commits).most_common(15):
        print(f"  {app:<28} {n:6,}")

    if args.mistakes:
        n = 0
        with open(args.mistakes, "w", encoding="utf-8") as f:
            for r in conv:
                if reselected(r) or fixed_after(r):
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                    n += 1
        print(f"\n変換ミスらしいもの {n:,} 件 → {args.mistakes}")


if __name__ == "__main__":
    main()

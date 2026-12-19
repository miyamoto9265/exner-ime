"""確認台の結果を集計し、除いた/直した/そのまま採用した数を記録する。

使い方:
  python tools/mck/review_stats.py items.jsonl reviews_dir/ --batch t4 [--log stats.jsonl]

reviews_dir は確認台の DB の reviews_<batch> を書き出したもの(1文書1ファイルの JSON)。
「直した」かどうかは status ではなく、下書き(items.jsonl)との差で判定する。
--log を付けると集計を1行の JSON として追記する(追記専用、時刻つき)。
"""
import argparse
import datetime
import glob
import json
import os
from collections import Counter, defaultdict

FIELDS = ("context", "text", "reading", "answers")


def load_reviews(d):
    out = {}
    for p in glob.glob(os.path.join(d, "*.json")):
        r = json.load(open(p, encoding="utf-8"))
        out[r.get("item_id") or os.path.splitext(os.path.basename(p))[0]] = r
    return out


def outcome(item, rev):
    """(結果, 直した欄の一覧)。結果は rejected / dropped(大問の中の1問だけ外した) / edited / accepted / unreviewed。"""
    if rev is None or rev.get("status") in (None, "draft"):
        return "unreviewed", []
    if rev["status"] in ("rejected", "dropped"):
        return rev["status"], []
    changed = [f for f in FIELDS if f in rev and rev[f] != item.get(f)]
    return ("edited" if changed else "accepted"), changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("items")
    ap.add_argument("reviews_dir")
    ap.add_argument("--batch", required=True)
    ap.add_argument("--log", default=None)
    args = ap.parse_args()

    items = [json.loads(l) for l in open(args.items, encoding="utf-8")]
    # superseded_by が付いた文は差し替え済み(重複の解消など)なので数えない
    items = [it for it in items if not it.get("superseded_by")]
    revs = load_reviews(args.reviews_dir)
    total = Counter()
    fields = Counter()
    by = defaultdict(Counter)
    tags = Counter()
    reasons = Counter()
    reasons_by = defaultdict(Counter)
    for it in items:
        res, changed = outcome(it, revs.get(it["id"]))
        total[res] += 1
        fields.update(changed)
        kind = it["kind"] if it["kind"] in ("pair", "set") else ("seeded" if it.get("seed_word") else "random")
        for key, val in (("genre", it["genre"]), ("kind", kind), ("model", it.get("model")),
                         ("answer_side", it.get("answer_side"))):
            by[f"{key}={val}"][res] += 1
        rv = revs.get(it["id"]) or {}
        tags.update(rv.get("tags") or [])
        if res != "unreviewed":  # 確認台で選んだ却下・修正の理由
            for k in rv.get("reasons") or []:
                reasons[(res, k)] += 1
                reasons_by[f"model={it.get('model')}"][k] += 1

    reviewed = sum(v for k, v in total.items() if k != "unreviewed")
    rec = {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "batch": args.batch, "items": len(items), "reviewed": reviewed, "outcome": dict(total),
           "edited_fields": dict(fields), "tags": dict(tags),
           "reasons": {f"{r}:{k}": v for (r, k), v in sorted(reasons.items())},
           "reasons_by": {k: dict(v) for k, v in sorted(reasons_by.items())},
           "by": {k: dict(v) for k, v in sorted(by.items())}}

    def pct(n):
        return f"{n / reviewed * 100:.0f}%" if reviewed else "-"
    print(f"{args.batch}: {len(items)} 文中 {reviewed} 文を確認済み")
    for k, name in (("accepted", "そのまま採用"), ("edited", "直して採用"), ("rejected", "除いた"), ("dropped", "大問の中で外した")):
        print(f"  {name}: {total[k]} ({pct(total[k])})")
    if fields:
        print("  直した欄:", ", ".join(f"{k} {v}" for k, v in fields.most_common()))
    if reasons:
        print("  理由:", ", ".join(f"{r}/{k} {v}" for (r, k), v in reasons.most_common()))
    for k, v in sorted(by.items()):
        done = sum(n for r, n in v.items() if r != "unreviewed")
        if done:
            print(f"  {k}: 採用 {v['accepted']} / 直し {v['edited']} / 除外 {v['rejected']} / 外し {v['dropped']}")
    if args.log:
        with open(args.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()

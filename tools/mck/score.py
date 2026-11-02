"""MCK-Bench の採点。

ベンチ(items.jsonl): {"id", "genre", "kind": single|pair, "pair_id"?, "context", "reading", "answers": [...]}
予測(predictions.jsonl): {"id", "candidates": [1位, 2位, ...]}   入力は reading と context(文脈あり条件)

指標:
  総合     … 8ジャンルそれぞれの文正解率(1位が許容解のどれかと一致)の単純平均
  文脈     … 文脈の対の対正解率(対の両方の1位が正解で1点)
  参考値   … 上位3つに正解がある率、文字誤り率(CER)
どれもブートストラップ(文または対を復元抽出して 1,000 回)で 95% 信頼区間を付ける。

使い方: python tools/mck/score.py items.jsonl predictions.jsonl [--boot 1000] [--json out.json]
"""
import argparse
import collections
import json
import random


def cer(ref, hyp):
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] / max(len(ref), 1)


def load(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def per_item(item, cands):
    top = cands[0] if cands else ""
    return {"top1": top in item["answers"], "top3": any(c in item["answers"] for c in cands[:3]),
            "cer": min(cer(a, top) for a in item["answers"])}


def summarize(units, genres):
    """units: [(genre, [per_item...], is_pair)] → 指標"""
    by_genre = collections.defaultdict(list)
    for g, rs, _ in units:
        by_genre[g].extend(rs)
    genre_acc = {g: sum(r["top1"] for r in by_genre[g]) / len(by_genre[g]) for g in genres if by_genre[g]}
    allr = [r for _, rs, _ in units for r in rs]
    pairs = [rs for _, rs, p in units if p]
    return {
        "overall": sum(genre_acc.values()) / len(genre_acc) if genre_acc else None,
        "context": sum(all(r["top1"] for r in rs) for rs in pairs) / len(pairs) if pairs else None,
        "top3": sum(r["top3"] for r in allr) / len(allr) if allr else None,
        "cer": sum(r["cer"] for r in allr) / len(allr) if allr else None,
        "genre": genre_acc,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("items")
    ap.add_argument("predictions")
    ap.add_argument("--boot", type=int, default=1000)
    ap.add_argument("--json")
    args = ap.parse_args()
    items = load(args.items)
    preds = {p["id"]: p.get("candidates", []) for p in load(args.predictions)}
    missing = [i["id"] for i in items if i["id"] not in preds]
    if missing:
        print(f"予測のない文が {len(missing)} 件あります(外れとして数えます)")
    genres = sorted({i["genre"] for i in items})

    # 採点の単位: 対は2文で1単位、それ以外は1文で1単位(ブートストラップもこの単位で抜く)
    groups = collections.OrderedDict()
    for i in items:
        groups.setdefault(i.get("pair_id") or i["id"], []).append(i)
    units = [(g[0]["genre"], [per_item(i, preds.get(i["id"], [])) for i in g], len(g) == 2) for g in groups.values()]
    point = summarize(units, genres)

    rng = random.Random(0)
    samples = [summarize([rng.choice(units) for _ in units], genres) for _ in range(args.boot)]

    def ci(get):
        vals = sorted(v for v in (get(s) for s in samples) if v is not None)
        if not vals:
            return None
        return [vals[int(0.025 * (len(vals) - 1))], vals[int(0.975 * (len(vals) - 1))]]

    result = {k: {"value": point[k], "ci95": ci(lambda s, k=k: s[k])} for k in ("overall", "context", "top3", "cer")}
    result["genre"] = {g: {"value": v, "ci95": ci(lambda s, g=g: s["genre"].get(g))} for g, v in point["genre"].items()}
    result["n_items"], result["n_pairs"] = len(items), sum(1 for u in units if u[2])

    def fmt(x):
        return "—" if x["value"] is None else f"{100 * x['value']:.1f} [{100 * x['ci95'][0]:.1f}, {100 * x['ci95'][1]:.1f}]"
    print(f"文 {result['n_items']}・対 {result['n_pairs']}")
    print("総合", fmt(result["overall"]), " 文脈", fmt(result["context"]), " 上位3", fmt(result["top3"]),
          " CER", fmt(result["cer"]))
    for g, v in result["genre"].items():
        print(" ", g, fmt(v))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()

"""MCK-Bench の採点。

ベンチ(items.jsonl): {"id", "genre", "kind": single|pair, "pair_id"?, "context", "reading", "answers": [...]}
予測(predictions.jsonl): {"id", "candidates": [1位, 2位, ...]}   入力は reading と context(文脈あり条件)

指標:
  総合     … 8ジャンルそれぞれの文正解率(1位が許容解のどれかと一致。全角/半角は同一視)の単純平均
  文脈     … 文脈の対の対正解率(対の両方の1位が正解で1点)
  参考値   … 上位3つに正解がある率、文字誤り率(CER)
どれもブートストラップ(文または対を復元抽出して 1,000 回)で 95% 信頼区間を付ける。

使い方: python tools/mck/score.py items.jsonl predictions.jsonl [--boot 1000] [--json out.json]
"""
import argparse
import collections
import json
import random
import unicodedata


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


def norm(s):
    """比較の前の正規化(NFKC)。全角と半角の数字・英字・記号を同一視する"""
    return unicodedata.normalize("NFKC", s or "")


def per_item(item, cands):
    answers = {norm(a) for a in item["answers"]}
    cands = [norm(c) for c in cands]
    top = cands[0] if cands else ""
    return {"top1": top in answers, "top3": any(c in answers for c in cands[:3]),
            "cer": min(cer(a, top) for a in answers)}


def summarize(units, genres):
    """units: [(genre, [per_item...], is_pair)] → 指標"""
    by_genre = collections.defaultdict(list)
    for g, rs, _ in units:
        by_genre[g].extend(rs)
    genre_acc = {g: sum(r["top1"] for r in by_genre[g]) / len(by_genre[g]) for g in genres if by_genre[g]}
    allr = [r for _, rs, _ in units for r in rs]
    pairs = [rs for _, rs, p in units if p == "pair"]
    sets = [rs for _, rs, p in units if p]  # 対も大問の一種(全問正解で1点)
    set_by_genre = collections.defaultdict(list)
    for g, rs, p in units:
        if p:
            set_by_genre[g].append(all(r["top1"] for r in rs))
    set_genre_acc = {g: sum(v) / len(v) for g, v in set_by_genre.items()}
    return {
        "overall": sum(genre_acc.values()) / len(genre_acc) if genre_acc else None,
        "set": sum(set_genre_acc.values()) / len(set_genre_acc) if set_genre_acc else None,
        "set_genre": set_genre_acc,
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
        groups.setdefault(i.get("set_id") or i.get("pair_id") or i["id"], []).append(i)
    units = [(g[0]["genre"], [per_item(i, preds.get(i["id"], [])) for i in g],
              ("pair" if g[0].get("pair_id") else "set" if g[0].get("set_id") else None)) for g in groups.values()]
    point = summarize(units, genres)

    rng = random.Random(0)
    samples = [summarize([rng.choice(units) for _ in units], genres) for _ in range(args.boot)]

    def ci(get):
        vals = sorted(v for v in (get(s) for s in samples) if v is not None)
        if not vals:
            return None
        return [vals[int(0.025 * (len(vals) - 1))], vals[int(0.975 * (len(vals) - 1))]]

    result = {k: {"value": point[k], "ci95": ci(lambda s, k=k: s[k])} for k in ("set", "overall", "context", "top3", "cer")}
    result["set_genre"] = {g: {"value": v, "ci95": ci(lambda s, g=g: s["set_genre"].get(g))} for g, v in point["set_genre"].items()}
    result["genre"] = {g: {"value": v, "ci95": ci(lambda s, g=g: s["genre"].get(g))} for g, v in point["genre"].items()}
    result["n_items"] = len(items)
    result["n_sets"], result["n_pairs"] = sum(1 for u in units if u[2]), sum(1 for u in units if u[2] == "pair")

    def fmt(x):
        return "—" if x["value"] is None else f"{100 * x['value']:.1f} [{100 * x['ci95'][0]:.1f}, {100 * x['ci95'][1]:.1f}]"
    print(f"文 {result['n_items']}・大問 {result['n_sets']}（うち対 {result['n_pairs']}）")
    print("大問(主)", fmt(result["set"]), " 文ごと", fmt(result["overall"]), " 文脈(対)", fmt(result["context"]),
          " 上位3", fmt(result["top3"]), " CER", fmt(result["cer"]))
    for g, v in result["genre"].items():
        print(" ", g, "大問", fmt(result["set_genre"].get(g, {"value": None})) if g in result["set_genre"] else "—", " 文ごと", fmt(v))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()

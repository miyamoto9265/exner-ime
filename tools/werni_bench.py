"""Werni の重みを AJIMEE・MCK-p1(文脈あり/なし)・読み付きの文のベンチ(CulturaX-bench-r2 など)で測る。

  python tools/werni_bench.py WEIGHTS.pt OUT.json --ajimee evaluation_items.json --mck items.jsonl \
      --bench cx=culturax-bench-r2.jsonl --bench fw=fineweb2-bench-r2.jsonl [--device cuda]

OUT.json には点数(scores)と文ごとの予測(preds)を書く。採点は bench-r2 の ev.py・cj1-final-eval/bench.py と同じ:
AJIMEE は expected_output のどれかと一致、MCK-p1 は NFKC で answers のどれかと一致(大問は全文が当たり)、
読み付きベンチは表記の完全一致。
"""
import argparse, json, os, sys, time, unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import train_werni as T  # noqa: E402
from eval_sentence import to_hiragana  # noqa: E402

N = lambda s: unicodedata.normalize("NFKC", s)  # noqa: E731


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("weights"); ap.add_argument("out")
    ap.add_argument("--ajimee"); ap.add_argument("--mck")
    ap.add_argument("--bench", action="append", default=[], help="名前=読み付きベンチの jsonl(context, segments)")
    ap.add_argument("--device", default=None)
    a = ap.parse_args()
    cv = T.Converter(a.weights, device=a.device)
    scores, preds, t = {}, {}, time.time()
    if a.ajimee:
        aj = json.load(open(a.ajimee, encoding="utf-8"))
        p = [cv.convert(x["context_text"], to_hiragana(x["input"])) for x in aj]
        scores["ajimee"] = round(100 * sum(h in x["expected_output"] for h, x in zip(p, aj)) / len(aj), 1)
        preds["ajimee"] = p
    if a.mck:
        items = [json.loads(l) for l in open(a.mck, encoding="utf-8")]
        for cond in ("ctx", "noctx"):
            p = [cv.convert(x["context"] if cond == "ctx" else "", x["reading"]) for x in items]
            sets, good = {}, 0
            for h, x in zip(p, items):
                g = N(h) in {N(y) for y in x["answers"]}
                good += g
                sets.setdefault(x["set_id"], []).append(g)
            scores[f"mck_{cond}_set"] = round(100 * sum(all(v) for v in sets.values()) / len(sets), 1)
            scores[f"mck_{cond}_sent"] = round(100 * good / len(items), 1)
            preds[f"mck_{cond}"] = p
    for spec in a.bench:
        name, path = spec.split("=", 1)
        R = [json.loads(l) for l in open(path, encoding="utf-8")]
        p = [cv.convert(r["context"], "".join(s["reading"] for s in r["segments"])) for r in R]
        scores[name] = round(100 * sum(h == "".join(s["surface"] for s in r["segments"]) for h, r in zip(p, R)) / len(R), 1)
        preds[name] = p
    scores["sec"] = round(time.time() - t)
    print(json.dumps(scores), flush=True)
    json.dump({"weights": a.weights, "scores": scores, "preds": preds}, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()

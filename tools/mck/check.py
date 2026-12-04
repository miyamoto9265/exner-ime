"""下書きを別の会社のモデルに判定させ、人の確認の前に落とす文に印を付ける。

判定: 自然さ(1〜5)、取り違え先に置き換えても成り立つか(正解が1つに決まらない)、読み、問題点。
読みは annotate.py の MeCab の読みと比べ、食い違えば needs_check にする(判定側の読みも誤りうるので落とさない)。
自動で落とす(auto_reject): natural<=2、swap_ok=true。呼び出しは calls.jsonl と同じ形で check_calls.jsonl に追記する。

使い方: python tools/mck/check.py items.jsonl --out checked.jsonl [--judge provider:model]
既定の判定役: 書き手が Anthropic なら openai:gpt-6.1-sol、それ以外は anthropic:claude-opus-5-5。
"""
import argparse
import json
import os
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from draft import call_anthropic, call_openai_compat, fill, git_commit, now, parse_json, sha  # noqa: E402

DEFAULT_JUDGE = {"anthropic": ("openai", "gpt-6.1-sol")}
FALLBACK = ("anthropic", "claude-opus-5-5")


def norm_reading(s):
    return "".join(ch for ch in (s or "") if not ch.isspace())


def judge_one(provider, model, prompt, params):
    if provider == "anthropic":
        return call_anthropic(model, prompt, params)
    return call_openai_compat(provider, model, prompt, params)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("items")
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default=None, help="provider:model。省略時は書き手と別の会社を選ぶ")
    ap.add_argument("--max-tokens", type=int, default=8000)
    args = ap.parse_args()
    template = open(os.path.join(HERE, "prompts", "check.txt"), encoding="utf-8").read()
    params = {"temperature": None, "max_tokens": args.max_tokens, "json_mode": False}
    commit = git_commit()
    log = os.path.join(os.path.dirname(os.path.abspath(args.out)), "check_calls.jsonl")
    items = [json.loads(l) for l in open(args.items, encoding="utf-8")]
    for it in items:
        if args.judge:
            jp, jm = args.judge.split(":", 1)
        else:
            jp, jm = DEFAULT_JUDGE.get(it.get("provider"), FALLBACK)
        if not it.get("confusable") and it.get("seed_pair") and it.get("seed_word") in it["seed_pair"]:
            it["confusable"] = [w for w in it["seed_pair"] if w != it["seed_word"]][0]
        if not it.get("seed_word") or not it.get("confusable"):
            it["check"] = {"skipped": "種の語がない"}
            continue
        prompt = fill(template, {"context": it.get("context", ""), "text": it["text"],
                                 "seed_word": it["seed_word"], "confusable": it["confusable"],
                                 "rule": f"使い分けの規則: {it['seed_note']}\n" if it.get("seed_note") else ""})
        rec = {"call_id": str(uuid.uuid4()), "item_id": it["id"], "provider": jp, "model_requested": jm,
               "params": params, "template": "check", "template_sha256": sha(template), "prompt": prompt,
               "prompt_sha256": sha(prompt), "git_commit": commit, "time_start": now()}
        try:
            raw, text, meta = judge_one(jp, jm, prompt, params)
            rec.update(meta, time_end=now(), response_raw=raw, response_text=text, response_sha256=sha(text))
            j = parse_json(text)
        except Exception as e:
            rec.update(time_end=now(), error=repr(e))
            j = None
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if j is None:
            it["check"] = {"error": rec.get("error", "JSON として読めない"), "call_id": rec["call_id"]}
            continue
        flags = []
        if int(j.get("natural") or 0) <= 2:
            flags.append("unnatural")
        if j.get("swap_ok") is True:
            flags.append("ambiguous")
        reading_ok = norm_reading(j.get("reading")) == norm_reading(it.get("reading"))
        it["check"] = {"judge": f"{jp}:{meta.get('model') or jm}", "call_id": rec["call_id"], **j,
                       "reading_match": reading_ok, "auto_reject": flags}
        variants = [v for v in (j.get("variants") or []) if isinstance(v, str) and v and v != it["text"]
                    and it["seed_word"] in v]
        if variants:  # 表記だけ違う形は別解に入れる(人の確認で直せる)
            it["answers"] = [it["text"]] + [v for v in variants if v not in it.get("answers", [])]
            it["variants_from_judge"] = variants
        if not reading_ok:
            it["needs_check"] = True
            it.setdefault("notes", []).append("判定役と読みが違う: " + str(j.get("reading")))
        if j.get("problems"):
            it.setdefault("notes", []).append("判定役の指摘: " + str(j["problems"]))
        print(it["text"][:30], flags, "読み一致" if reading_ok else "読み不一致", file=sys.stderr)
    with open(args.out, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    n = sum(1 for it in items if it.get("check", {}).get("auto_reject"))
    print(f"{len(items)} 文を判定、自動で落とす {n}、読み不一致 "
          f"{sum(1 for it in items if it.get('check', {}).get('reading_match') is False)}")


if __name__ == "__main__":
    main()

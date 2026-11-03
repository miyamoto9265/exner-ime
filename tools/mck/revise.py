"""人の確認で却下された大問を、メモに沿って別の会社のモデルに書き直させる。

入力(1行1大問): {"set_id", "genre", "provider", "set_words", "seed_pair", "seed_rule", "seed_note", "note",
                 "items": [{"id", "seed_word", "context", "full_text"}]}
出力は draft.py の set の下書きと同じ形(drafts.jsonl)。呼び出しは calls.jsonl に追記する。
元の大問の set_id は revised_from に、メモは review_note に残す。
書き手: 元の下書きが Anthropic なら openai:gpt-6.1-terra、それ以外は anthropic:claude-opus-5-5。

使い方: python tools/mck/revise.py rejected.jsonl --out <dir> [--writer provider:model]
"""
import argparse
import json
import os
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from draft import call_anthropic, call_openai_compat, fill, git_commit, now, parse_json, sha  # noqa: E402

WRITER = {"anthropic": ("openai", "gpt-6.1-terra")}
FALLBACK = ("anthropic", "claude-opus-5-5")


def shared_reading(reader, words):
    """大問の語に共通する読み(Mozc 辞書)。無ければ None"""
    from annotate import readings_all
    common = None
    for w in words:
        r = readings_all(reader.tagger, w)
        common = r if common is None else common & r
    return sorted(common)[0] if common else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rejected")
    ap.add_argument("--out", required=True)
    ap.add_argument("--writer", default=None, help="provider:model。省略時は元の書き手と別の会社")
    ap.add_argument("--set-size", default="2,4")
    ap.add_argument("--min-len", type=int, default=15)
    ap.add_argument("--max-len", type=int, default=45)
    ap.add_argument("--max-tokens", type=int, default=16000)
    args = ap.parse_args()
    from annotate import Reader
    reader = Reader()
    genres = json.load(open(os.path.join(HERE, "genres.json"), encoding="utf-8"))
    template = open(os.path.join(HERE, "prompts", "revise.txt"), encoding="utf-8").read()
    n_min, n_max = (int(x) for x in args.set_size.split(","))
    os.makedirs(args.out, exist_ok=True)
    commit = git_commit()
    sets = [json.loads(l) for l in open(args.rejected, encoding="utf-8")]
    for s in sets:
        if args.writer:
            wp, wm = args.writer.split(":", 1)
        else:
            wp, wm = WRITER.get(s.get("provider"), FALLBACK)
        g = genres[s["genre"]]
        params = {"temperature": 1.0 if wp != "openai" else None, "max_tokens": args.max_tokens, "json_mode": wp != "anthropic"}
        if wp == "openai":
            params["temperature"] = None
        items_txt = "\n".join(f"  問{i}(正解「{it['seed_word']}」) 文脈: {it['context']}\n     対象文: {it['full_text']}"
                              for i, it in enumerate(s["items"], 1))
        values = {"genre_name": g["name"], "genre_desc": g["desc"], "reading": s.get("reading") or "",
                  "words": "／".join("「" + w + "」" for w in s["set_words"]),
                  "rule": f"使い分けの規則: {s['seed_note']}" if s.get("seed_note") else "",
                  "items": items_txt, "note": s["note"], "n_min": n_min, "n_max": n_max,
                  "min_len": args.min_len, "max_len": args.max_len}
        prompt = fill(template, values)
        call_id = str(uuid.uuid4())
        rec = {"call_id": call_id, "provider": wp, "model_requested": wm, "genre": s["genre"], "kind": "set",
               "revised_from": s["set_id"], "review_note": s["note"], "params": params, "template": "revise",
               "template_sha256": sha(template), "prompt_sha256": sha(prompt), "prompt": prompt,
               "git_commit": commit, "time_start": now()}
        try:
            if wp == "anthropic":
                raw, text, meta = call_anthropic(wm, prompt, params)
            else:
                raw, text, meta = call_openai_compat(wp, wm, prompt, params)
            rec.update(meta, time_end=now(), response_raw=raw, response_text=text, response_sha256=sha(text))
            j = parse_json(text)
        except Exception as e:
            rec.update(time_end=now(), error=repr(e))
            j = None
        with open(os.path.join(args.out, "calls.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if j is None:
            print("失敗:", s["set_words"], rec.get("error"), file=sys.stderr)
            continue
        its = [it for it in j.get("items", []) if it.get("seed_word") and it.get("text")]
        sides = [it["seed_word"] for it in its]
        if not (n_min <= len(its) <= n_max) or len(sides) != len(set(sides)):
            print(f"大問の形が合わない(問数 {len(its)}, 語 {sides}):", s["set_words"], file=sys.stderr)
            continue
        reading = shared_reading(reader, sides)
        if reading is None:
            print(f"読みが揃わない {sides}(要確認として残す):", s["set_words"], file=sys.stderr)
        sid = str(uuid.uuid4())
        pair = [w for w in s["seed_pair"] if w in sides] or sides[:2]
        if len(pair) == 1:
            pair = [pair[0]] + [w for w in sides if w != pair[0]][:1]
        base = {"call_id": call_id, "provider": wp, "model": meta.get("model"), "genre": s["genre"],
                "time": rec["time_end"]}
        with open(os.path.join(args.out, "drafts.jsonl"), "a", encoding="utf-8") as f:
            for it in its:
                w = it["seed_word"]
                d = dict(base, id=str(uuid.uuid4()), kind="set", set_id=sid, seeded=True,
                         context=it.get("context", ""), text=it["text"], seed_word=w, seed_pair=pair,
                         set_words=sides, seed_source=s.get("seed_source"),
                         confusable="／".join(x for x in sides if x != w), why=it.get("why"),
                         candidates=None, seed_rule=s.get("seed_rule"), seed_note=s.get("seed_note"),
                         tags=list(s.get("tags") or []), revised_from=s["set_id"], review_note=s["note"],
                         revise_changed=j.get("changed"))
                if reading is None:
                    d["needs_check"] = True
                    d["notes"] = ["書き直し後の語の読みが揃わない: " + "／".join(sides)]
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
        print(f"{s['genre']} {'／'.join(s['set_words'])} → {'／'.join(sides)} ({meta.get('model')}): {j.get('changed')}")
        time.sleep(0.5)


if __name__ == "__main__":
    main()

"""MCK-Bench の下書きを LLM に書かせ、呼び出しをすべて記録する。

1回の呼び出し = 1ジャンル × 1場面。種(実際の誤変換の語の組、make_seeds.py)を使う場合と使わない場合がある。
記録は追記だけで、既存の行は書き換えない:
  <out>/calls.jsonl  … 呼び出しごと: 会社、要求したモデル、API が返したモデル、リクエスト ID、時刻(UTC)、
                        パラメーター、テンプレートとプロンプトの SHA-256、生の応答とその SHA-256、git のコミット
  <out>/drafts.jsonl … 下書きの文ごと: 文 ID、呼び出し ID、ジャンル、種類(single / pair)、文脈、対象文、種

使い方:
  python tools/mck/draft.py --provider deepseek --model deepseek-v4-pro --genre chat --kind single --calls 2 --out data/mck/drafts
  python tools/mck/draft.py ... --kind pair --seeds data/mck/seeds.jsonl
"""
import argparse
import datetime
import hashlib
import json
import os
import random
import subprocess
import sys
import time
import uuid

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

# OpenAI 互換の chat/completions を持つ会社だけ、ここに足す
PROVIDERS = {
    "deepseek": {"url": "https://api.deepseek.com/chat/completions", "key_env": "DEEPSEEK_API_KEY"},
    "openai": {"url": "https://api.openai.com/v1/chat/completions", "key_env": "OPENAI_API_KEY"},
    "xai": {"url": "https://api.x.ai/v1/chat/completions", "key_env": "XAI_API_KEY", "stream": True},
    "google": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "key_env": "GEMINI_API_KEY", "stream": True},
}


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def git_commit():
    try:
        out = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", ROOT, "status", "--porcelain", "--", "tools/mck"], capture_output=True, text=True).stdout.strip()
        return out + ("+dirty" if dirty else "")
    except Exception:
        return None


def fill(template, values):
    for k, v in values.items():
        template = template.replace("{" + k + "}", str(v))
    return template


def call_anthropic(model, prompt, params):
    """Messages API を stream で呼ぶ。api.anthropic.com は NO_PROXY に入っていて鍵を差し込む中継を
    素通りするので、環境変数を無視して中継を明示する。"""
    key = os.environ.get("ANTHROPIC_API_KEY", "dummy")
    body = {"model": model, "max_tokens": params["max_tokens"],
            "messages": [{"role": "user", "content": prompt}], "stream": True}
    if params.get("temperature") is not None:  # 新しいモデルは temperature を受け付けないことがある
        body["temperature"] = params["temperature"]
    sess = requests.Session()
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy and key == "dummy":  # 鍵を環境変数で渡したときは直接つなぐ
        sess.trust_env = False
        sess.proxies = {"https": proxy}
        sess.verify = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE") or True
    r = sess.post("https://api.anthropic.com/v1/messages", json=body, timeout=600, stream=True,
                  headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    r.raise_for_status()
    msg, parts, events = {}, [], 0
    for line in r.iter_lines(decode_unicode=False):
        line = line.decode("utf-8") if line else ""
        if not line.startswith("data:"):
            continue
        e = json.loads(line[5:].strip())
        events += 1
        if e["type"] == "message_start":
            msg = e["message"]
        elif e["type"] == "content_block_delta" and e["delta"].get("type") == "text_delta":
            parts.append(e["delta"]["text"])
        elif e["type"] == "message_delta":
            msg.setdefault("usage", {}).update(e.get("usage") or {})
            msg["stop_reason"] = e["delta"].get("stop_reason")
    text = "".join(parts)
    j = dict(msg, content=[{"type": "text", "text": text}], stream_events=events)
    return j, text, {"model": j.get("model"), "request_id": r.headers.get("request-id") or j.get("id")}


def call_openai_compat(provider, model, prompt, params):
    p = PROVIDERS[provider]
    key = os.environ.get(p["key_env"], "dummy")  # 鍵を差し込むプロキシ越しなら仮の値でよい
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            }
    if params.get("temperature") is not None:
        body["temperature"] = params["temperature"]
    # OpenAI の推論型モデルは max_tokens を受け付けず max_completion_tokens を使う
    body["max_completion_tokens" if provider == "openai" else "max_tokens"] = params["max_tokens"]
    if params.get("json_mode"):
        body["response_format"] = {"type": "json_object"}
    if p.get("stream"):  # 応答が遅いモデルは、中継が30秒で切るので流しながら受け取る
        return stream_openai_compat(p["url"], key, body)
    r = requests.post(p["url"], json=body, timeout=600, headers={"Authorization": f"Bearer {key}"})
    r.raise_for_status()
    j = r.json()
    text = j["choices"][0]["message"]["content"]
    return j, text, {"model": j.get("model"), "request_id": r.headers.get("x-request-id") or j.get("id"),
                     "system_fingerprint": j.get("system_fingerprint")}


def stream_openai_compat(url, key, body):
    """stream=true で受け、チャンクをつないで非ストリームと同じ形の記録にする(チャンクも全部残す)。"""
    body = dict(body, stream=True, stream_options={"include_usage": True})
    r = requests.post(url, json=body, timeout=600, stream=True, headers={"Authorization": f"Bearer {key}"})
    r.raise_for_status()
    chunks, parts, reasoning = [], [], []
    for line in r.iter_lines(decode_unicode=False):
        line = line.decode("utf-8") if line else ""
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        c = json.loads(data)
        chunks.append(c)
        for ch in c.get("choices") or []:
            d = ch.get("delta") or {}
            parts.append(d.get("content") or "")
            reasoning.append(d.get("reasoning_content") or "")
    last = chunks[-1] if chunks else {}
    first = chunks[0] if chunks else {}
    text = "".join(parts)
    j = {"id": first.get("id"), "model": first.get("model"), "system_fingerprint": first.get("system_fingerprint"),
         "usage": last.get("usage"), "content": text, "reasoning_content": "".join(reasoning) or None,
         "stream_chunks": len(chunks)}
    return j, text, {"model": j["model"], "request_id": r.headers.get("x-request-id") or j["id"],
                     "system_fingerprint": j["system_fingerprint"]}


def parse_json(text):
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1].rsplit("```", 1)[0]
    return json.loads(t)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True, choices=sorted(PROVIDERS) + ["anthropic"])
    ap.add_argument("--model", required=True)
    ap.add_argument("--genre", required=True)
    ap.add_argument("--kind", choices=["single", "pair", "set"], default="single",
                    help="set: 同じ読みの組ごとに2〜4問の大問(全問正解で1点)")
    ap.add_argument("--set-size", default="2,4", help="set の問数の下限,上限")
    ap.add_argument("--extra-words", type=int, default=2,
                    help="set で、組の2語に加えて候補に添える同じ読みの語の数(3問以上はこれらを正解に使う)")
    ap.add_argument("--seeded", action="store_true", help="single で種の語を1つ使わせる")
    ap.add_argument("--choose", type=int, default=0,
                    help="single で種の組をこの数だけ候補として見せ、場面に合う語をモデルに選ばせる(押し付けない)")
    ap.add_argument("--seeds", default=os.path.join(ROOT, "data", "mck", "seeds.jsonl"),
                    help="種のファイル。カンマ区切りで複数指定できる(JWTD と Mozc 辞書など)")
    ap.add_argument("--calls", type=int, default=1)
    ap.add_argument("--n", type=int, default=5, help="single で1回に書かせる組の数")
    ap.add_argument("--min-len", type=int, default=15)
    ap.add_argument("--max-len", type=int, default=45)
    ap.add_argument("--temperature", type=float, default=1.0)
    ap.add_argument("--max-tokens", type=int, default=16000, help="推論型のモデルは考える分も含むので大きめに")
    ap.add_argument("--json-mode", action="store_true", help="response_format で JSON を強制する(対応する API だけ)")
    ap.add_argument("--corrected-ratio", type=float, default=0.7,
                    help="種付き単文で、JWTD で直した後の語(多い方の向き)を正解にする割合。残りは逆側")
    ap.add_argument("--rng-seed", type=int, default=None, help="場面と種の選び方の乱数の種(記録する)")
    ap.add_argument("--homophone-seeds", default=None,
                    help="set の「同じ読みの別の語」を探す範囲に足す種ファイル(カンマ区切り。候補の組には使わない)")
    ap.add_argument("--used-pairs", default=None,
                    help="既に使った組を候補から外す。items.jsonl をコンマ区切りで(seed_pair を見る)")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "mck", "drafts"))
    args = ap.parse_args()

    genres = json.load(open(os.path.join(HERE, "genres.json"), encoding="utf-8"))
    g = genres[args.genre]
    tname = {"pair": "context_pair", "set": "set"}.get(args.kind) or ("sentences_choose" if args.choose else "sentences")
    tpath = os.path.join(HERE, "prompts", tname + ".txt")
    template = open(tpath, encoding="utf-8").read()
    seeds = []
    if args.kind == "set" and not args.choose:
        args.choose = 12  # 大問は候補から組を選ばせる
    homophones = {}  # 読み → 語の集合(大問で3問目以降の正解に使う、同じ読みの別の語)
    if args.kind == "set" and args.extra_words:
        from annotate import Reader
        reader = Reader()
        words = set()
        for path in (args.seeds.split(",") + (args.homophone_seeds or "").split(",")
                     + [os.path.join(ROOT, "tools", "mck", "seeds_kana.jsonl")]):
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    for sd in map(json.loads, f):
                        words.update((sd["a"], sd["b"]))
        for w in words:
            homophones.setdefault(reader.read(w)[0], set()).add(w)
    if args.kind in ("pair", "set") or args.seeded or args.choose:
        ok = ("homophone",) if (args.kind in ("pair", "set") or args.choose) else ("homophone", "same_lemma")
        for path in args.seeds.split(","):
            with open(path, encoding="utf-8") as f:
                seeds += [s for s in map(json.loads, f) if s.get("type", "homophone") in ok]
        if args.used_pairs:
            used = set()
            for path in args.used_pairs.split(","):
                with open(path, encoding="utf-8") as f:
                    for it in map(json.loads, f):
                        if it.get("seed_pair"):
                            used.add(tuple(it["seed_pair"]))
            seeds = [s for s in seeds if (s["a"], s["b"]) not in used and (s["b"], s["a"]) not in used]
        if args.kind == "pair":  # 両方向に直されている組は、文脈で決まる組の候補
            seeds = [s for s in seeds if "a_to_b" not in s or min(s["a_to_b"], s["b_to_a"]) >= 3]
    rng_seed = args.rng_seed if args.rng_seed is not None else random.SystemRandom().randrange(2**31)
    rng = random.Random(rng_seed)
    os.makedirs(args.out, exist_ok=True)
    commit = git_commit()
    params = {"temperature": args.temperature, "max_tokens": args.max_tokens, "json_mode": args.json_mode}

    for _ in range(args.calls):
        scene = rng.choice(g["scenes"])
        seed = rng.choice(seeds) if seeds else None
        call_seeds = rng.sample(seeds, args.choose or args.n) if (seeds and args.kind in ("single", "set")) else None
        n_min, n_max = (int(x) for x in args.set_size.split(","))
        values = {"genre_name": g["name"], "genre_desc": g["desc"], "scene": scene, "n": args.n,
                  "n_min": n_min, "n_max": n_max,
                  "min_len": args.min_len, "max_len": args.max_len, "seed_instruction": "", "seed_field": ""}
        if seed:
            values.update(seed_a=seed["a"], seed_b=seed["b"])
            if args.kind == "set":
                chosen = []
                for sd in call_seeds:
                    r = reader.read(sd["a"])[0] if homophones else None
                    others = sorted(homophones.get(r, set()) - {sd["a"], sd["b"]}) if r else []
                    extra = rng.sample(others, min(args.extra_words, len(others)))
                    chosen.append({"pair": [sd["a"], sd["b"]], "extra": extra, "reading": r, "source": sd.get("source"),
                                   "rule": sd.get("rule"), "note": sd.get("note")})
                values["candidates"] = "\n".join(
                    f"  {i}. 「{c['pair'][0]}」／「{c['pair'][1]}」"
                    + (f"(使い分け: {c['note']})" if c.get("note") else "")
                    + (f"　同じ読みの別の語: {'、'.join('「' + w + '」' for w in c['extra'])}" if c["extra"] else "")
                    for i, c in enumerate(chosen, 1))
            if args.kind == "single":  # 1組に1語ずつ、違う種を使う
                lines, chosen = [], []
                for i, sd in enumerate(call_seeds, 1):
                    if "a_to_b" in sd:  # JWTD: a_to_b は a を b に直した回数。直した後の語を主に正解にする
                        fixed = sd["b"] if sd["a_to_b"] >= sd["b_to_a"] else sd["a"]
                        side = "corrected" if rng.random() < args.corrected_ratio else "reverse"
                        w = fixed if side == "corrected" else (sd["a"] if fixed == sd["b"] else sd["b"])
                    else:  # 向きのない種(Mozc 辞書)は無作為
                        side, w = "random", rng.choice([sd["a"], sd["b"]])
                    other = sd["b"] if w == sd["a"] else sd["a"]
                    chosen.append({"word": w, "pair": [sd["a"], sd["b"]], "source": sd.get("source"),
                                   "answer_side": side})
                    chosen[-1]["other"] = other
                    lines.append(f"  {i}. 使う語「{w}」／取り違え先「{other}」" if args.choose
                                 else f"  {i}組目: 「{w}」(同じ読みの「{other}」と取り違えやすい)")
                values["candidates"] = "\n".join(lines)
                values["seed_instruction"] = ("使う語: 各組の対象文に、次の語を自然な形で1回ずつ入れる。"
                                              "活用させてよい。不自然になる語は無理に使わず、seed_word を空にする\n"
                                              + "\n".join(lines) + "\n")
                values["seed_field"] = ', "seed_word": "(使った語)"'
        prompt = fill(template, values)
        call_id = str(uuid.uuid4())
        rec = {"call_id": call_id, "provider": args.provider, "model_requested": args.model,
               "genre": args.genre, "kind": args.kind, "scene": scene,
               "seed": (chosen if (seed and args.kind in ("single", "set")) else seed), "rng_seed": rng_seed,
               "params": params, "template": tname, "template_sha256": sha(template),
               "prompt_sha256": sha(prompt), "prompt": prompt, "git_commit": commit, "time_start": now()}
        try:
            if args.provider == "anthropic":
                raw, text, meta = call_anthropic(args.model, prompt, params)
            else:
                raw, text, meta = call_openai_compat(args.provider, args.model, prompt, params)
            rec.update(meta, time_end=now(), response_raw=raw, response_text=text, response_sha256=sha(text))
        except Exception as e:  # 失敗も記録する
            rec.update(time_end=now(), error=repr(e))
        with open(os.path.join(args.out, "calls.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if "error" in rec:
            print("失敗:", rec["error"], file=sys.stderr)
            continue

        try:
            j = parse_json(text)
        except Exception as e:
            print("JSON として読めない応答:", call_id, e, file=sys.stderr)
            continue
        drafts = []
        base = {"call_id": call_id, "provider": args.provider, "model": meta.get("model"),
                "genre": args.genre, "time": rec["time_end"]}
        if args.kind == "pair":
            if j.get("skip"):
                continue
            pid = str(uuid.uuid4())
            for side, w in (("a", seed["a"]), ("b", seed["b"])):
                drafts.append(dict(base, id=str(uuid.uuid4()), kind="pair", pair_id=pid, side=side,
                                   context=j.get("context_" + side, ""), text=j.get("text_" + side, ""),
                                   seed_word=w, seed_pair=[seed["a"], seed["b"]]))
        elif args.kind == "set":
            if j.get("skip"):
                continue
            try:
                sd = chosen[int(j.get("candidate")) - 1]
            except (TypeError, ValueError, IndexError):
                print("候補の番号が読めない応答:", call_id, file=sys.stderr)
                continue
            sid = str(uuid.uuid4())
            allowed = sd["pair"] + sd.get("extra", [])
            its = [it for it in j.get("items", []) if it.get("seed_word") in allowed and it.get("text")]
            sides = [it["seed_word"] for it in its]
            lo = min(n_min, len(allowed))  # 同じ読みの別の語が無い組は2問でよい
            if (not (lo <= len(its) <= n_max) or not set(sd["pair"]) <= set(sides)
                    or len(sides) != len(set(sides))):  # 同じ語を2問以上の正解にしない
                print(f"大問の形が合わない(問数 {len(its)}, 語 {sides}):", call_id, file=sys.stderr)
                continue
            for it in its:
                w = it["seed_word"]
                drafts.append(dict(base, id=str(uuid.uuid4()), kind="set", set_id=sid, seeded=True,
                                   context=it.get("context", ""), text=it["text"], seed_word=w,
                                   seed_pair=sd["pair"], set_words=sides, seed_source=sd["source"],
                                   confusable="／".join(x for x in sides if x != w),
                                   why=it.get("why"), candidates=[c["pair"] for c in chosen],
                                   seed_rule=sd.get("rule"), seed_note=sd.get("note"),
                                   tags={"kana_writing": ["かな書き"], "katakana": ["カタカナ"]}.get(sd.get("rule"), [])))
        else:
            for k, it in enumerate(j.get("items", [])):
                if args.choose:  # モデルが選んだ候補の番号から種を引く
                    try:
                        sd = chosen[int(it.get("candidate")) - 1]
                    except (TypeError, ValueError, IndexError):
                        sd = None
                else:
                    sd = chosen[k] if (seed and k < len(chosen)) else None
                used = it.get("seed_word") or None
                drafts.append(dict(base, id=str(uuid.uuid4()), kind="single", seeded=bool(sd and used),
                                   context=it.get("context", ""), text=it.get("text", ""),
                                   seed_word=used, seed_pair=sd["pair"] if sd else None,
                                   seed_source=sd["source"] if sd else None,
                                   answer_side=sd.get("answer_side") if sd else None,
                                   confusable=sd.get("other") if sd else None, why=it.get("why"),
                                   candidates=[c["word"] for c in chosen] if args.choose else None))
        with open(os.path.join(args.out, "drafts.jsonl"), "a", encoding="utf-8") as f:
            for d in drafts:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
        print(f"{args.genre} {args.kind} {meta.get('model')}: {len(drafts)} 文")
        time.sleep(0.5)


if __name__ == "__main__":
    main()

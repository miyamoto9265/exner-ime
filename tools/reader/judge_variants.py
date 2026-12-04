"""読みの評価を「揺れを許す」形にするための判定。各評価文について、基準の読みと各システムの読みを並べ、
それぞれが正しい読みとして成立するかを Claude に判定させる(どれが基準かは見せない)。鍵は環境変数 ANTHROPIC_API_KEY。

  python judge_variants.py evalsys.json out.jsonl [model] [effort]
evalsys.json: {"gold": {文: 基準の読み}, "sys": {システム名: {文: 読み}}}
out.jsonl の各行: {"text", "ok": {読み: true/false}}
"""
import json, sys, random, hashlib, concurrent.futures as cf
import anthropic

client = anthropic.Anthropic()
SYSTEM = ("日本語の文の読みを判定する。各問には文と、読みの候補(a, b, c…)がある。読みは、かな漢字変換で打つときのひらがなで、記号は除いてある。"
          "数字やアルファベットは読み上げた形、カタカナ語はひらがな(長音は「ー」)、助詞の「は」「へ」「を」は書かれたとおり。"
          "候補のそれぞれについて、その文の読みとして正しいかを判定する。"
          "正しい = その文脈でその語をそう読むことが標準的に認められる。複数の候補が正しいこともある"
          "(例: 日本 にほん/にっぽん、良い よい/いい、その他 そのた/そのほか、行く いく/ゆく)。"
          "誤り = その文脈では読まない読み、字の抜けや余り、連濁・促音・助数詞の音の誤り、固有名詞の読み違い。"
          "固有名詞で確信が持てないときは、一般的な読みを正しいとし、珍しい読みは誤りとする。"
          '出力は JSON だけ: {"answers": [{"n": 1, "ok": {"a": true, "b": false}}, …]} (問の順、全候補について)。')
USAGE = {"in": 0, "out": 0}

def ask(qs, model, effort):
    resp = client.beta.messages.create(
        model=model, max_tokens=16000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": effort}, system=SYSTEM, messages=[{"role": "user", "content": "\n".join(qs)}])
    USAGE["in"] += resp.usage.input_tokens; USAGE["out"] += resp.usage.output_tokens
    if resp.stop_reason == "refusal": raise RuntimeError("refusal")
    text = "".join(b.text for b in resp.content if b.type == "text"); i = text.find("{")
    if i < 0: raise ValueError("no JSON: " + text[:80])
    return json.JSONDecoder().raw_decode(text[i:])[0]["answers"]

def work(chunk, model, effort):
    qs = []
    for i, (t, cs) in enumerate(chunk):
        qs.append(f"{i+1}. 文: {t}\n" + "\n".join(f"   {chr(97+k)}: {c}" for k, c in enumerate(cs)))
    for attempt in range(3):
        try:
            ans = ask(qs, model, effort)
            out = []
            for (t, cs), a in zip(chunk, ans):
                ok = a["ok"]; out.append({"text": t, "ok": {c: bool(ok[chr(97+k)]) for k, c in enumerate(cs)}})
            if len(out) == len(chunk): return out
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as e:
            import time; time.sleep(10 * (attempt + 1))
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            pass
    print("FAILED chunk", chunk[0][0][:20], file=sys.stderr); return []

if __name__ == "__main__":
    d = json.load(open(sys.argv[1], encoding="utf-8")); outp = sys.argv[2]
    model = sys.argv[3] if len(sys.argv) > 3 else "claude-opus-5-5"; effort = sys.argv[4] if len(sys.argv) > 4 else "medium"
    limit = int(sys.argv[5]) if len(sys.argv) > 5 else 0
    items = []
    for t, g in d["gold"].items():
        cs = {g} | {s[t] for s in d["sys"].values() if s.get(t)}
        if len(cs) < 2: continue
        cs = sorted(cs); random.Random(int(hashlib.md5(t.encode()).hexdigest(), 16)).shuffle(cs)   # 基準がどれかは見せない
        items.append((t, cs[:12]))
    if limit: items = items[:limit]
    chunks = [items[i:i + 8] for i in range(0, len(items), 8)]
    n = 0
    with open(outp, "w", encoding="utf-8") as f, cf.ThreadPoolExecutor(6) as ex:
        for res in ex.map(lambda c: work(c, model, effort), chunks):
            for r in res: f.write(json.dumps(r, ensure_ascii=False) + "\n"); n += 1
            f.flush()
    print(model, effort, "sentences", n, "/", len(items), "tokens in/out", USAGE["in"], USAGE["out"])

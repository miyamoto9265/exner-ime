"""読みモデルの試し(decoder 版): 小さい decoder を「文 → 読み(ひらがな)」で追加学習し、評価文の読みを生成する。

  python dec_train.py output.jsonl outdir --base sbintuitions/sarashina2.2-1b [--lora 64] [--plamo]
output.jsonl は {"text", "claude"}(Claude の読み、かなだけ)。10 文に 1 文(md5 % 10 == 0)が評価用で、reader_train.py と同じ分け方。
出力: outdir/pred.jsonl(評価文ごとの生成結果)、outdir/result.json(文一致・速さ)。
"""
import json, sys, argparse, random, time, hashlib, os, re, math
import torch, torch.nn.functional as F
from transformers import AutoTokenizer, AutoModelForCausalLM

def hira(s): return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)
def norm(s): return re.sub(r"[^ぁ-ゖー]", "", hira(s))

ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out")
ap.add_argument("--base", required=True); ap.add_argument("--epochs", type=float, default=3); ap.add_argument("--lr", type=float, default=2e-5)
ap.add_argument("--bs", type=int, default=16); ap.add_argument("--lora", type=int, default=0); ap.add_argument("--plamo", action="store_true")
ap.add_argument("--lattice", help="評価文の候補の網 {text, cands:[[語ごとの読み候補]]}。あれば網の中だけで読みを選ぶ(語単位のビーム)")
ap.add_argument("--beam", type=int, default=3)
ap.add_argument("--pre", help="下地学習用のデータ {text, claude}(OpenJTalk の読みなど)。先にこれで学習してから本来のデータで仕上げる")
ap.add_argument("--pre-epochs", type=float, default=1); ap.add_argument("--pre-lr", type=float, default=0); ap.add_argument("--lr2", type=float, default=0, help="仕上げの学習率(既定は --lr)")
ap.add_argument("--limit", type=int, default=0); ap.add_argument("--test-limit", type=int, default=0); ap.add_argument("--gen-bs", type=int, default=64)
a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); torch.manual_seed(0); random.seed(0)
dev = "cuda" if torch.cuda.is_available() else "cpu"
def log(*x):
    print(*x, flush=True)

rows = [json.loads(l) for l in open(a.src, encoding="utf-8")]
rows = [r for r in rows if r.get("claude") and r.get("text")]
is_test = lambda r: int(hashlib.md5(r["text"].encode()).hexdigest(), 16) % 10 == 0
test = [r for r in rows if is_test(r)]; train = [r for r in rows if not is_test(r)]
if a.limit: train = train[:a.limit]
if a.test_limit: test = test[:a.test_limit]
log("train", len(train), "test", len(test), "base", a.base, "lora", a.lora)

tok = AutoTokenizer.from_pretrained(a.base, trust_remote_code=True)
if a.plamo:
    # PLaMo の書式(PFML3)。出力の言語名を ja-kana として、かなへの「翻訳」として学習する
    def prompt(t): return ("<|plamo:tag|>dataset<|plamo:msg|>translation<|plamo:tag|>input<|plamo:msg|>" + t.replace("<|plamo:", "<|plamo :")
                           + "<|plamo:tag|>output<|plamo:key|>lang<|plamo:val|>ja-kana<|plamo:msg|>")
    END = tok("<|plamo:tag|>", add_special_tokens=False)["input_ids"]
else:
    def prompt(t): return "次の文の読みをひらがなで書く。\n文: " + t + "\n読み: "
    END = [tok.eos_token_id]
assert len(END) == 1, END
END = END[0]; PAD = tok.pad_token_id if tok.pad_token_id is not None else END
BOS = tok.bos_token_id
def enc_prompt(t):
    ids = list(tok(prompt(t))["input_ids"])
    return ids if BOS is None or (ids and ids[0] == BOS) else [BOS] + ids
def enc_target(r): return list(tok(r, add_special_tokens=False)["input_ids"]) + [END]
log("example", tok.convert_ids_to_tokens(enc_prompt("3分で着いた。") + enc_target("さんぷんでついた")))

fp = torch.bfloat16 if (a.lora and dev == "cuda") else torch.float32
model = AutoModelForCausalLM.from_pretrained(a.base, trust_remote_code=True, dtype=fp).to(dev)
if a.lora:
    from peft import LoraConfig, get_peft_model
    model = get_peft_model(model, LoraConfig(r=a.lora, lora_alpha=2 * a.lora, lora_dropout=0.0, target_modules="all-linear", task_type="CAUSAL_LM"))
    for n, p in model.named_parameters():
        if p.requires_grad: p.data = p.data.float()
params = [p for p in model.parameters() if p.requires_grad]
log("params", sum(p.numel() for p in model.parameters()) / 1e6, "M  trainable", sum(p.numel() for p in params) / 1e6, "M")
amp = lambda: torch.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda")

def fit(rows_, epochs, lr, tag):
    ex = [(enc_prompt(r["text"]), enc_target(r["claude"])) for r in rows_]
    steps = int(epochs * (len(ex) // a.bs)); opt = torch.optim.AdamW(params, lr=lr, weight_decay=0.0)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=max(steps, 2), pct_start=0.05, anneal_strategy="cos")
    step = 0; t0 = time.time(); model.train()
    while step < steps:
        ex.sort(key=lambda e: len(e[0]) + len(e[1]) + random.random() * 8)
        bat = [ex[i:i + a.bs] for i in range(0, len(ex) - a.bs + 1, a.bs)]; random.shuffle(bat)
        for b in bat:
            if step >= steps: break
            L = max(len(p) + len(t) for p, t in b)
            ids = torch.full((len(b), L), PAD); lab = torch.full((len(b), L), -100); att = torch.zeros((len(b), L), dtype=torch.long)
            for i, (p, t) in enumerate(b):
                ids[i, :len(p) + len(t)] = torch.tensor(p + t); lab[i, len(p):len(p) + len(t)] = torch.tensor(t); att[i, :len(p) + len(t)] = 1
            ids, lab, att = ids.to(dev), lab.to(dev), att.to(dev)
            with amp(): lg = model(input_ids=ids, attention_mask=att).logits
            m = lab[:, 1:] != -100          # 読みの位置だけで損失を計算する(語彙全体の点数を fp32 に広げるとメモリを食う)
            loss = F.cross_entropy(lg[:, :-1][m].float(), lab[:, 1:][m])
            opt.zero_grad(); loss.backward(); torch.nn.utils.clip_grad_norm_(params, 1.0); opt.step(); sched.step(); step += 1
            if step % 100 == 0 or step == 1: log(f"{tag} step {step}/{steps} loss {loss.item():.4f} {time.time()-t0:.0f}s")
    return steps, time.time() - t0

def generate():
    model.eval(); order = sorted(range(len(test)), key=lambda i: len(test[i]["text"])); preds = [None] * len(test); t0 = time.time(); ntok = 0
    with torch.no_grad():
        for s in range(0, len(order), a.gen_bs):
            idx = order[s:s + a.gen_bs]; ps = [enc_prompt(test[i]["text"]) for i in idx]; L = max(map(len, ps))
            ids = torch.full((len(ps), L), PAD); att = torch.zeros((len(ps), L), dtype=torch.long)
            for i, p in enumerate(ps): ids[i, L - len(p):] = torch.tensor(p); att[i, L - len(p):] = 1      # 左詰めの詰め物
            mx = min(256, int(2.5 * max(len(test[i]["text"]) for i in idx)) + 12)
            with amp(): out = model.generate(input_ids=ids.to(dev), attention_mask=att.to(dev), do_sample=False, max_new_tokens=mx, eos_token_id=END, pad_token_id=PAD)
            for i, o in zip(idx, out[:, L:].tolist()):
                if END in o: o = o[:o.index(END)]
                ntok += len(o) + 1; preds[i] = tok.decode(o, skip_special_tokens=True)
    return preds, time.time() - t0, ntok

pre_res = {}
if a.pre:
    pre = [json.loads(l) for l in open(a.pre, encoding="utf-8")]
    tt = {r["text"] for r in test}; pre = [r for r in pre if r["text"] not in tt]
    ps, psec = fit(pre, a.pre_epochs, a.pre_lr or a.lr, "pre")
    preds, _, _ = generate()
    with open(a.out + "/pred_pre.jsonl", "w", encoding="utf-8") as f:
        for r, p in zip(test, preds): f.write(json.dumps({"text": r["text"], "claude": r["claude"], "pred": norm(p)}, ensure_ascii=False) + "\n")
    pre_res = {"pre_n": len(pre), "pre_steps": ps, "pre_sec": round(psec), "pre_sent": sum(norm(p) == r["claude"] for r, p in zip(test, preds)) / len(test)}
    log("PRE", json.dumps(pre_res))
steps, train_sec = fit(train, a.epochs, a.lr2 or a.lr, "fit") if a.epochs > 0 else (0, 0.0)


preds, gen_sec, ntok = generate()
hit = raw = 0
with open(a.out + "/pred.jsonl", "w", encoding="utf-8") as f:
    for r, p in zip(test, preds):
        hit += norm(p) == r["claude"]; raw += p != norm(p)
        f.write(json.dumps({"text": r["text"], "claude": r["claude"], "pred": norm(p), "raw": p}, ensure_ascii=False) + "\n")
lat_res = {}
if a.lattice:
    lat = {}
    for l in open(a.lattice, encoding="utf-8"):
        r = json.loads(l); lat[r["text"]] = r["cands"]
    def score(pairs):
        """pairs=[(prompt ids, 読みの文字列, 終わりを付けるか)] → 読み部分の対数確率の和"""
        out = []
        for s0 in range(0, len(pairs), 96):
            b = [(p, list(tok(h, add_special_tokens=False)["input_ids"]) + ([END] if e else [])) for p, h, e in pairs[s0:s0 + 96]]
            L = max(len(p) + len(t) for p, t in b)
            ids = torch.full((len(b), L), PAD); att = torch.zeros((len(b), L), dtype=torch.long)
            for i, (p, t) in enumerate(b): ids[i, :len(p) + len(t)] = torch.tensor(p + t); att[i, :len(p) + len(t)] = 1
            with amp(): lp = F.log_softmax(model(input_ids=ids.to(dev), attention_mask=att.to(dev)).logits.float(), -1)
            g = lp[:, :-1].gather(-1, ids[:, 1:].to(dev).unsqueeze(-1)).squeeze(-1).cpu()   # g[i, k] = 位置 k+1 のトークンの対数確率
            for i, (p, t) in enumerate(b):
                out.append(g[i, len(p) - 1:len(p) + len(t) - 1].sum().item())
        return out
    t0 = time.time(); lhit = ln = 0; f = open(a.out + "/pred_lattice.jsonl", "w", encoding="utf-8")
    with torch.no_grad():
        for r in test:
            cs = lat.get(r["text"])
            if not cs: continue
            p = enc_prompt(r["text"]); beams = [""]
            for wi, c in enumerate(cs):
                c = list(dict.fromkeys(c))
                if len(c) == 1: beams = [h + c[0] for h in beams]; continue
                hyp = list(dict.fromkeys(h + x for h in beams for x in c))
                # 次の語の先頭まで見てから比べる(語の境目でのトークンの切れ方の差を減らす)
                nxt = next((x[0] for x in cs[wi + 1:] if len(x) == 1 and x[0]), "")
                sc = score([(p, h + nxt[:2], False) for h in hyp])
                beams = [h for _, h in sorted(zip(sc, hyp), reverse=True)[:a.beam]]
            if len(beams) > 1:
                sc = score([(p, h, True) for h in beams]); beams = [h for _, h in sorted(zip(sc, beams), reverse=True)]
            ln += 1; lhit += beams[0] == r["claude"]
            f.write(json.dumps({"text": r["text"], "claude": r["claude"], "pred": beams[0]}, ensure_ascii=False) + "\n")
    f.close(); lat_res = {"lattice_n": ln, "lattice_sent": lhit / max(ln, 1), "lattice_sec": round(time.time() - t0, 1), "beam": a.beam}
res = {"base": a.base, "lora": a.lora, "n": len(test), "sent": hit / len(test), "non_kana_outputs": raw, "train": len(train), "steps": steps, "lr": a.lr,
       "train_sec": round(train_sec), "gen_sec": round(gen_sec, 1), "sent_per_sec": round(len(test) / gen_sec, 1), "tok_per_sec": round(ntok / gen_sec)}
res.update(lat_res); res.update(pre_res)
json.dump(res, open(a.out + "/result.json", "w"), ensure_ascii=False); log("RESULT", json.dumps(res, ensure_ascii=False))

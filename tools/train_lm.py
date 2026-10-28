"""手元のモデル(rinna/japanese-gpt2-small)を、候補どうしの比較でファインチューニングする。

採点は src/exner/local_lm.py と同じ: 候補ごとに log P(候補 + 後ろの文節 | 前の文脈)。前後の文節は Mozc の1位で埋める。
損失 = 候補の点数を softmax にしたときの、正解の候補の交差エントロピー
     + LM_WEIGHT × 正解の候補(+後ろの文節)のトークンあたりの負の対数尤度(元の日本語の力を保つため)
事前確率の項は学習では使わない(評価で重みを振って選ぶ)。

使い方: python tools/train_lm.py [--data data/homophones/train.jsonl] [--out models/lm-ft] [--limit N]
  必要: torch、transformers(GPU 推奨)。評価は python tools/eval_local.py <dev> --torch models/lm-ft
"""
import argparse
import json
import math
import os
import random
import sys
import time

import sentencepiece as spm
import torch
from huggingface_hub import hf_hub_download
from transformers import AutoModelForCausalLM, get_linear_schedule_with_warmup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner import local_lm  # noqa: E402

BASE = "rinna/japanese-gpt2-small"
BOS = local_lm.BOS


def build(path, sp, limit):
    """[(文脈の id 列, [候補ごとの id 列], 正解の番号)]"""
    items = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f):
            if limit and n >= limit:
                break
            ex = json.loads(line)
            segs = ex["segments"]
            for i, s in enumerate(segs):
                cands = s["cands"][:local_lm.MAX_CANDS]
                if len(cands) < 2 or s["surface"] not in cands:
                    continue
                left = ex["context"] + "".join(x["cands"][0] for x in segs[:i])
                right = "".join(x["cands"][0] for x in segs[i + 1:])
                ctx = [BOS] + sp.encode(left)[-local_lm.MAX_CONTEXT:] if left else [BOS]
                items.append((ctx, [sp.encode(c + right) for c in cands], cands.index(s["surface"])))
    return items


def batch_loss(model, batch, device, lm_weight):
    seqs, spans, groups = [], [], []
    for ctx, conts, gold in batch:
        start = len(seqs)
        for c in conts:
            seqs.append(ctx + c)
            spans.append((len(ctx), len(c)))
        groups.append((start, len(conts), gold))
    width = max(map(len, seqs))
    ids = torch.zeros((len(seqs), width), dtype=torch.long)
    mask = torch.zeros_like(ids)
    for i, s in enumerate(seqs):
        ids[i, :len(s)] = torch.tensor(s)
        mask[i, :len(s)] = 1
    ids, mask = ids.to(device), mask.to(device)
    # 語彙全体の確率は、採点するトークンの位置だけで出す(全位置で出すと GPU のメモリが足りない)
    rows = torch.cat([torch.full((n,), i) for i, (_, n) in enumerate(spans)]).to(device)
    cols = torch.cat([torch.arange(p - 1, p + n - 1) for p, n in spans]).to(device)
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        hidden = model.transformer(input_ids=ids, attention_mask=mask).last_hidden_state
        logits = model.lm_head(hidden[rows, cols])
    logp = torch.log_softmax(logits.float(), dim=-1).gather(-1, ids[rows, cols + 1].unsqueeze(-1)).squeeze(-1)
    lens = torch.tensor([n for _, n in spans], device=device)
    scores = torch.zeros(len(seqs), device=device).index_add(0, rows, logp)
    ce, lm, right = 0.0, 0.0, 0
    for start, n, gold in groups:
        s = scores[start:start + n]
        ce = ce + torch.nn.functional.cross_entropy(s[None], torch.tensor([gold], device=device))
        lm = lm - s[gold] / lens[start + gold]
        right += int(s.argmax().item() == gold)
    return (ce + lm_weight * lm) / len(groups), right


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(ROOT, "data", "homophones", "train.jsonl"))
    ap.add_argument("--out", default=os.path.join(ROOT, "models", "lm-ft"))
    ap.add_argument("--limit", type=int, default=0, help="先頭から N 文だけ使う")
    ap.add_argument("--epochs", type=float, default=1.0)
    ap.add_argument("--batch", type=int, default=4, help="1回の forward に使う文節の数")
    ap.add_argument("--accum", type=int, default=4, help="何回分の勾配をためてから更新するか")
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--lm-weight", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    spiece = hf_hub_download(BASE, "spiece.model")
    sp = spm.SentencePieceProcessor(model_file=spiece)
    items = build(args.data, sp, args.limit)
    print(f"文節 {len(items)}", flush=True)

    model = AutoModelForCausalLM.from_pretrained(BASE).to(device).train()
    steps = math.ceil(len(items) * args.epochs / (args.batch * args.accum))
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    sched = get_linear_schedule_with_warmup(opt, int(steps * 0.05), steps)
    order, t0, loss_sum, right, seen = [], time.perf_counter(), 0.0, 0, 0
    for step in range(steps):
        for _ in range(args.accum):
            if len(order) < args.batch:
                order += random.sample(range(len(items)), len(items))
            batch = [items[i] for i in order[:args.batch]]
            del order[:args.batch]
            loss, r = batch_loss(model, batch, device, args.lm_weight)
            (loss / args.accum).backward()
            loss_sum += loss.item() / args.accum
            right += r
            seen += len(batch)
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()
        opt.zero_grad(set_to_none=True)
        if (step + 1) % 200 == 0 or step + 1 == steps:
            print(f"{step + 1}/{steps} 損失 {loss_sum / 200:.3f} 正解率 {right / seen:.1%} "
                  f"{time.perf_counter() - t0:.0f}s", flush=True)
            loss_sum, right, seen = 0.0, 0, 0
        if (step + 1) % 1000 == 0:  # 途中で止まっても、そこまでのモデルを評価できるように
            save(model, spiece, args.out + f"-step{step + 1}")
    save(model, spiece, args.out)


def save(model, spiece, out):
    os.makedirs(out, exist_ok=True)
    model.save_pretrained(out)
    with open(spiece, "rb") as src, open(os.path.join(out, "spiece.model"), "wb") as dst:
        dst.write(src.read())
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()

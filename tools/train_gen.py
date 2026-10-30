"""生成型の変換モデルを学習する。日本語で事前学習済みの小さな言語モデルに、
「前の文脈 <読み> カタカナの読み <出力> 表記 </s>」の並びで、表記の部分だけを予測させる。

データは tools/make_gen_data.py の出力(<data>/train-*.jsonl.gz、dev-0000.jsonl.gz)。
IME の入力に合わせ、学習の文の多くは、文末の記号を外したり後ろを語の切れ目で切ったりしてから使う(augment)。
一定の歩数ごとに dev の文を貪欲法で変換し、文正解率を出して保存する。

使い方: python tools/train_gen.py [--base llm-jp/llm-jp-3-150m] [--data data/gen] [--out models/gen-v1]
                                 [--steps 150000] [--batch 128] [--lr 3e-4]
  必要: torch、transformers(GPU)。変換は Generator(フォルダー).convert(文脈, 読み)。
"""
import argparse
import glob
import gzip
import json
import math
import os
import random
import time

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

BASE = "llm-jp/llm-jp-3-150m"
READING, OUTPUT = "<読み>", "<出力>"
MAX_CONTEXT = 40     # 文脈として使う文字数(後ろから)
MAX_LEN = 256


def to_katakana(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def setup_tokenizer(tok):
    tok.add_special_tokens({"additional_special_tokens": [READING, OUTPUT]})
    return tok.convert_tokens_to_ids(READING), tok.convert_tokens_to_ids(OUTPUT)


class Encoder:
    def __init__(self, tok):
        self.tok = tok
        self.r_id, self.o_id = setup_tokenizer(tok) if READING not in tok.get_vocab() else (
            tok.convert_tokens_to_ids(READING), tok.convert_tokens_to_ids(OUTPUT))
        self.bos = [tok.bos_token_id] if tok.bos_token_id is not None else []

    def prompt(self, context, reading):
        ids = self.bos + self.tok.encode(context[-MAX_CONTEXT:], add_special_tokens=False) if context else self.bos
        return ids + [self.r_id] + self.tok.encode(to_katakana(reading), add_special_tokens=False) + [self.o_id]

    def example(self, ex):
        p = self.prompt(ex["ctx"], ex["reading"])
        out = self.tok.encode(ex["surface"], add_special_tokens=False) + [self.tok.eos_token_id]
        ids = (p + out)[:MAX_LEN]
        return ids, len(p)


_tagged = False


def augment(ex, rng):
    """IME の入力は文の途中で終わることが多いので、文末の記号を外したり、後ろの何語かを切り落としたりする。"""
    global _tagged
    import make_gen_data
    surface, reading = ex["surface"], ex["reading"]
    r = rng.random()
    if r < 0.35 and len(surface) > 1 and surface[-1] in "。！？" and reading.endswith(surface[-1]):
        return dict(ex, surface=surface[:-1], reading=reading[:-1])
    if r < 0.65 and not make_gen_data.DIGITS.search(surface):
        if not _tagged:
            make_gen_data._init()
            _tagged = True
        toks = make_gen_data.tokens(surface)
        if toks and len(toks) > 2 and "".join(r for _, r in toks) == reading:
            cut = rng.randrange(1, len(toks))
            return dict(ex, surface="".join(s for s, _ in toks[:cut]), reading="".join(r for _, r in toks[:cut]))
    return ex


class Stream(torch.utils.data.IterableDataset):
    """学習データを、ばらした順に読み続ける。DataLoader の各プロセスは別のファイルを受け持つ。"""

    def __init__(self, paths, batch_size, seed, base):
        self.paths, self.batch_size, self.seed, self.base = paths, batch_size, seed, base

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        wid, nw = (info.id, info.num_workers) if info else (0, 1)
        paths = list(self.paths[wid::nw] or self.paths)
        rng = random.Random(self.seed * 1000 + wid)
        enc = Encoder(AutoTokenizer.from_pretrained(self.base))
        buf = []
        while True:
            rng.shuffle(paths)
            for p in paths:
                with gzip.open(p, "rt", encoding="utf-8") as f:
                    for line in f:
                        buf.append(enc.example(augment(json.loads(line), rng)))
                        if len(buf) == self.batch_size * 50:
                            rng.shuffle(buf)
                            # 長さの近いものをまとめて詰め物を減らす
                            buf.sort(key=lambda x: len(x[0]))
                            batches = [buf[i:i + self.batch_size] for i in range(0, len(buf), self.batch_size)]
                            rng.shuffle(batches)
                            for b in batches:
                                yield collate(b, enc.tok.pad_token_id or 0)
                            buf = []


def collate(items, pad):
    width = max(len(ids) for ids, _ in items)
    input_ids = torch.full((len(items), width), pad, dtype=torch.long)
    labels = torch.full((len(items), width), -100, dtype=torch.long)
    mask = torch.zeros((len(items), width), dtype=torch.long)
    for i, (ids, p) in enumerate(items):
        input_ids[i, :len(ids)] = torch.tensor(ids)
        labels[i, p:len(ids)] = torch.tensor(ids[p:])
        mask[i, :len(ids)] = 1
    return input_ids, labels, mask


class Generator:
    """学習したモデルで、読みの文を変換する(評価用。tools/eval_sentence.py から使う)。"""

    def __init__(self, model_dir, device=None):
        self.dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.tok = AutoTokenizer.from_pretrained(model_dir)
        self.enc = Encoder(self.tok)
        self.model = AutoModelForCausalLM.from_pretrained(model_dir, dtype=torch.float32).to(self.dev).eval()

    def convert(self, context, reading):
        return self.convert_batch([(context, reading)])[0]

    def pieces(self):
        if not hasattr(self, "_pieces"):
            self._pieces = [None if p.startswith("<") and p.endswith(">") else p
                            for p in self.tok.convert_ids_to_tokens(list(range(len(self.tok))))]
        return self._pieces

    @torch.inference_mode()
    def convert_constrained(self, context, reading, edges, topk=64):
        """出力を、読みのラティス(tools/lattice.py の辺)のどれかの道筋の表記に縛って、貪欲法で変換する。
        各歩で点数の高いトークンから順に、道筋を続けられる最初のものを選ぶ。終わりは読みを使い切ったときだけ許す。"""
        n = len(reading)
        by_start = {}
        for st, en, w, _ in edges:
            by_start.setdefault(st, set()).add((en, w))
        states = {(0, None, 0)}   # (位置, 途中の語, 語の中で進んだ文字数)。語の途中なら位置は語の終わり

        def advance(states, text):
            for ch in text:
                nxt = set()
                for pos, w, o in states:
                    if w is None:
                        for en, w2 in by_start.get(pos, ()):
                            if w2[0] == ch:
                                nxt.add((en, None, 0) if len(w2) == 1 else (en, w2, 1))
                    elif w[o] == ch:
                        nxt.add((pos, None, 0) if o + 1 == len(w) else (pos, w, o + 1))
                states = nxt
                if not states:
                    break
            return states

        pieces, eos = self.pieces(), self.tok.eos_token_id
        inp = torch.tensor([self.enc.prompt(context, reading)], device=self.dev)
        past, out = None, []
        for _ in range(2 * n + 8):
            o = self.model(input_ids=inp, past_key_values=past, use_cache=True)
            past = o.past_key_values
            logits = o.logits[0, -1]
            chosen = None
            for order in (logits.topk(topk).indices.tolist(), logits.argsort(descending=True).tolist()):
                for t in order:
                    if t == eos:
                        if (n, None, 0) in states:
                            chosen = t
                            break
                        continue
                    piece = pieces[t]
                    if not piece:
                        continue
                    piece = piece.lstrip("▁") if not out else piece
                    if not piece or "▁" in piece:
                        continue
                    nxt = advance(states, piece)
                    if nxt:
                        chosen, states = t, nxt
                        break
                if chosen is not None:
                    break
            if chosen is None or chosen == eos:
                break
            out.append(chosen)
            inp = torch.tensor([[chosen]], device=self.dev)
        return self.tok.decode(out, skip_special_tokens=True).strip()

    @torch.inference_mode()
    def score(self, context, reading, cands):
        """候補ごとの log P(候補 </s> | 文脈, 読み)。全候補を1回の計算でまとめて採点する。"""
        p = self.enc.prompt(context, reading)
        outs = [self.tok.encode(c, add_special_tokens=False) + [self.tok.eos_token_id] for c in cands]
        width = len(p) + max(map(len, outs))
        ids = torch.full((len(cands), width), self.tok.pad_token_id or 0, dtype=torch.long)
        mask = torch.zeros_like(ids)
        for i, o in enumerate(outs):
            ids[i, :len(p) + len(o)] = torch.tensor(p + o)
            mask[i, :len(p) + len(o)] = 1
        ids, mask = ids.to(self.dev), mask.to(self.dev)
        logits = self.model(input_ids=ids, attention_mask=mask).logits[:, len(p) - 1:-1].float()
        lp = logits.log_softmax(-1).gather(-1, ids[:, len(p):, None])[..., 0] * mask[:, len(p):]
        return lp.sum(-1).tolist()

    @torch.inference_mode()
    def convert_batch(self, pairs):
        prompts = [self.enc.prompt(c, r) for c, r in pairs]
        width = max(map(len, prompts))
        pad = self.tok.pad_token_id or 0
        ids = torch.full((len(prompts), width), pad, dtype=torch.long)
        mask = torch.zeros_like(ids)
        for i, p in enumerate(prompts):   # 左詰めの詰め物
            ids[i, width - len(p):] = torch.tensor(p)
            mask[i, width - len(p):] = 1
        longest = max(len(r) for _, r in pairs)
        out = self.model.generate(ids.to(self.dev), attention_mask=mask.to(self.dev), do_sample=False,
                                  max_new_tokens=2 * longest + 8, eos_token_id=self.tok.eos_token_id,
                                  pad_token_id=pad)
        return [self.tok.decode(o[width:], skip_special_tokens=True).strip() for o in out]


def evaluate(model, tok, path, dev, limit=500):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        exs = [json.loads(line) for _, line in zip(range(limit), f)]
    g = Generator.__new__(Generator)
    g.dev, g.tok, g.enc, g.model = dev, tok, Encoder(tok), model
    model.eval()
    right = 0
    for i in range(0, len(exs), 64):
        chunk = exs[i:i + 64]
        hyps = g.convert_batch([(e["ctx"], e["reading"]) for e in chunk])
        right += sum(h == e["surface"] for h, e in zip(hyps, chunk))
    model.train()
    return right / len(exs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--data", default="data/gen")
    ap.add_argument("--out", default="models/gen-v1")
    ap.add_argument("--steps", type=int, default=150000)
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--warmup", type=int, default=2000)
    ap.add_argument("--eval-every", type=int, default=5000)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--resume", action="store_true", help="<out>/last から続ける")
    args = ap.parse_args()

    dev = "cuda"
    torch.backends.cuda.matmul.allow_tf32 = True
    tok = AutoTokenizer.from_pretrained(args.base)
    setup_tokenizer(tok)
    src = os.path.join(args.out, "last") if args.resume else args.base
    model = AutoModelForCausalLM.from_pretrained(src, dtype=torch.float32, attn_implementation="sdpa")
    model.resize_token_embeddings(len(tok))
    model.to(dev).train()
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01, betas=(0.9, 0.98), fused=True)
    start = 0
    if args.resume:
        state = torch.load(os.path.join(args.out, "last", "train_state.pt"), map_location="cpu")
        opt.load_state_dict(state["opt"])
        start = state["step"]

    def lr_at(step):
        if step < args.warmup:
            return args.lr * step / args.warmup
        t = (step - args.warmup) / max(1, args.steps - args.warmup)
        return args.lr * (0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * min(t, 1.0))))

    paths = sorted(glob.glob(os.path.join(args.data, "train-*.jsonl.gz")))
    loader = torch.utils.data.DataLoader(Stream(paths, args.batch, start + 1, args.base), batch_size=None,
                                         num_workers=args.workers, prefetch_factor=8, persistent_workers=True)
    dev_path = os.path.join(args.data, "dev-0000.jsonl.gz")
    best = -1.0
    t0, seen_tok, loss_sum, n_sum = time.time(), 0, 0.0, 0
    step = start
    for input_ids, labels, mask in loader:
        if step >= args.steps:
            break
        for g in opt.param_groups:
            g["lr"] = lr_at(step)
        input_ids, labels, mask = input_ids.to(dev, non_blocking=True), labels.to(dev), mask.to(dev)
        with torch.autocast("cuda", dtype=torch.bfloat16):
            loss = model(input_ids=input_ids, attention_mask=mask, labels=labels).loss
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        opt.zero_grad(set_to_none=True)
        step += 1
        seen_tok += int(mask.sum())
        loss_sum += loss.item() if step % 50 == 0 else 0.0
        n_sum += step % 50 == 0
        if step % 500 == 0:
            el = time.time() - t0
            print(f"{step}/{args.steps} 損失 {loss_sum / max(n_sum, 1):.4f} lr {lr_at(step):.2e} "
                  f"{seen_tok / el:.0f} tok/s {el:.0f}s", flush=True)
            loss_sum, n_sum = 0.0, 0
        if step % args.eval_every == 0 or step == args.steps:
            acc = evaluate(model, tok, dev_path, dev)
            print(f"  dev 文正解率 {acc:.1%}", flush=True)
            last = os.path.join(args.out, "last")
            model.save_pretrained(last)
            tok.save_pretrained(last)
            torch.save({"opt": opt.state_dict(), "step": step}, os.path.join(last, "train_state.pt"))
            if acc > best:
                best = acc
                model.save_pretrained(args.out)
                tok.save_pretrained(args.out)
    print(f"wrote {args.out} (dev 最高 {best:.1%})")


if __name__ == "__main__":
    main()

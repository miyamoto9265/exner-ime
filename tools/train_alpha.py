"""Broca-α(Exner 0.4)のかな漢字変換モデルを一から学習する。

並び: <s> 前の文脈(表記の文字) <入力> 読み(かな) <出力> 表記(文字) </s>。表記の部分だけを予測させる。
  - 表記の語彙は文字単位(データで多い順に約 7000 字)。無い文字は UTF-8 のバイトに分ける。入力と出力で埋め込みを共有する
  - 読みはかな 1 文字ずつ。かなの埋め込みに、直前までの 2 文字・3 文字の並びのハッシュの埋め込み(小さい次元から
    射影)を足す(語彙を増やさずに、入力側の「語」の手がかりを増やす)
  - 本体は Llama 型(RMSNorm・RoPE・SwiGLU・GQA)の深くて細い Transformer
データは tools/make_alpha_data.py の出力(文書ごとに語の区切り付きの文)。学習の例はその場で作る:
文の前の部分を文脈に回す、文末の記号や後ろの語を落とす、次の文までつなげる、文脈を短くする・無くす。

使い方: python tools/train_alpha.py --data data/alpha --out models/alpha-mini [--examples 10000000]
          [--layers 24 --dim 512 --heads 8 --kv-heads 2 --ffn 1408] [--batch 256 --lr 1e-3]
  必要: torch(GPU)。変換は Alpha(フォルダー).convert(文脈, 読み)(tools/eval_sentence.py の alpha:<フォルダー>)。
"""
import argparse
import copy
import collections
import glob
import gzip
import json
import math
import os
import random
import time

import torch
import torch.nn as nn
import torch.nn.functional as F

PAD, BOS, EOS, IN, OUT = range(5)
BYTE0 = 5             # 5..260 がバイト
CHAR0 = BYTE0 + 256   # ここから文字
END_PUNCT = "。！？"


# ---------------------------------------------------------------- 語彙

class Vocab:
    def __init__(self, chars, kana, buckets):
        self.chars, self.kana, self.buckets = chars, kana, buckets
        self.char_id = {c: CHAR0 + i for i, c in enumerate(chars)}
        self.kana_id = {c: 2 + i for i, c in enumerate(kana)}  # 0: 詰め物、1: 知らないかな

    @property
    def size(self):
        return CHAR0 + len(self.chars)

    def encode_text(self, s):
        out = []
        for c in s:
            i = self.char_id.get(c)
            if i is None:
                out.extend(BYTE0 + b for b in c.encode("utf-8"))
            else:
                out.append(i)
        return out

    def decode(self, ids):
        buf, out = bytearray(), []
        for i in ids:
            if BYTE0 <= i < CHAR0:
                buf.append(i - BYTE0)
                continue
            if buf:
                out.append(buf.decode("utf-8", errors="ignore"))
                buf = bytearray()
            if i >= CHAR0:
                out.append(self.chars[i - CHAR0])
        if buf:
            out.append(buf.decode("utf-8", errors="ignore"))
        return "".join(out)

    def encode_reading(self, r):
        """(かなの番号, 2 文字の並びのハッシュ, 3 文字の並びのハッシュ)。ハッシュは 1..buckets(0 は無し)。"""
        k = [self.kana_id.get(c, 1) for c in r]
        bi = [0][:len(k)] + [1 +(k[i - 1] * 1000003 + k[i]) % self.buckets for i in range(1, len(k))]
        tri = [0, 0][:len(k)] + [1 + ((k[i - 2] * 1000003 + k[i - 1]) * 998244353 + k[i]) % self.buckets
                                for i in range(2, len(k))]
        return k, bi, tri

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"chars": "".join(self.chars), "kana": "".join(self.kana), "buckets": self.buckets}, f,
                      ensure_ascii=False)

    @classmethod
    def load(cls, path):
        d = json.load(open(path, encoding="utf-8"))
        return cls(list(d["chars"]), list(d["kana"]), d["buckets"])


def build_vocab(paths, max_chars, buckets, docs=200_000):
    chars, kana = collections.Counter(), collections.Counter()
    n = 0
    for p in paths:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                for s, r in json.loads(line)["sents"]:
                    chars.update(s.replace("|", ""))
                    if r:
                        kana.update(r.replace("|", ""))
                n += 1
                if n >= docs:
                    break
        if n >= docs:
            break
    # 3 バイトの文字を 1 字にするだけの価値があるのは、ある程度出てくる文字だけ
    keep = [c for c, k in chars.most_common(max_chars) if k >= 5]
    return Vocab(keep, [c for c, _ in kana.most_common()], buckets)


# ---------------------------------------------------------------- データ

def make_example(sents, i, rng, max_ctx):
    """sents[i] を正解にした (文脈, 読み, 表記)。無理なら None。"""
    surf, read = sents[i][0].split("|"), sents[i][1].split("|")
    if len(surf) != len(read):
        return None
    # 次の文までつなげる(長い入力に慣れさせる)
    if rng.random() < 0.15 and i + 1 < len(sents) and sents[i + 1][1]:
        s2, r2 = sents[i + 1][0].split("|"), sents[i + 1][1].split("|")
        if len(s2) == len(r2):
            surf, read = surf + s2, read + r2
    head = ""
    r = rng.random()
    if r < 0.3 and len(surf) > 2:
        cut = rng.randrange(1, len(surf) - 1)
        head, surf, read = "".join(surf[:cut]), surf[cut:], read[cut:]
    r = rng.random()
    if r < 0.3 and len(surf) > 2:
        cut = rng.randrange(1, len(surf))
        surf, read = surf[:cut], read[:cut]
    elif r < 0.6 and surf[-1] in END_PUNCT and read[-1] == surf[-1]:
        surf, read = surf[:-1], read[:-1]
    surface, reading = "".join(surf), "".join(read)
    if not surface or len(reading) > 96 or len(surface) > 96:
        return None
    if rng.random() < 0.12:
        ctx = head
    else:
        prev = "".join(s[0].replace("|", "") for s in sents[max(0, i - 8):i])
        ctx = prev + head
        n = max_ctx if rng.random() < 0.6 else rng.randrange(0, max_ctx + 1)
        ctx = ctx[-n:] if n else ""
    return ctx, reading, surface


def encode(vocab, ctx, reading, surface=None):
    """(文字の番号, かなの番号, 2 文字ハッシュ, 3 文字ハッシュ, 正解ラベル)。surface が None なら <出力> まで。"""
    c = [BOS] + vocab.encode_text(ctx) + [IN]
    k, bi, tri = vocab.encode_reading(reading)
    chars = c + [PAD] * len(k) + [OUT]
    kana = [0] * len(c) + k + [0]
    b2 = [0] * len(c) + bi + [0]
    b3 = [0] * len(c) + tri + [0]
    labels = [-100] * len(chars)
    if surface is not None:
        out = vocab.encode_text(surface) + [EOS]
        chars, kana, b2, b3 = chars + out, kana + [0] * len(out), b2 + [0] * len(out), b3 + [0] * len(out)
        # labels[t] は t の次の文字の正解: <出力> の位置で表記の 1 文字目を当て、</s> の位置では何も当てない
        labels = [-100] * (len(c) + len(k)) + out + [-100]
    return chars, kana, b2, b3, labels


class Stream(torch.utils.data.IterableDataset):
    def __init__(self, paths, vocab, batch, seed, max_ctx, src_keep, extra=(), extra_ratio=0.0):
        self.paths, self.vocab, self.batch, self.seed = paths, vocab, batch, seed
        self.max_ctx, self.src_keep = max_ctx, src_keep
        self.extra, self.extra_ratio = extra, extra_ratio

    def extra_examples(self, wid, nw, rng):
        """追加のデータ(Claude で作った文章)の例を、繰り返し出す。"""
        docs = []
        for p in self.extra:
            with open(p, encoding="utf-8") as f:
                docs.extend(json.loads(line)["sents"] for k, line in enumerate(f) if k % nw == wid)
        while True:
            rng.shuffle(docs)
            for sents in docs:
                for i, (_, r) in enumerate(sents):
                    if r:
                        ex = make_example(sents, i, rng, self.max_ctx)
                        if ex:
                            yield ex

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        wid, nw = (info.id, info.num_workers) if info else (0, 1)
        paths = list(self.paths[wid::nw] or self.paths)
        rng = random.Random(self.seed * 1000 + wid)
        buf = []
        extra = self.extra_examples(wid, nw, rng) if self.extra else None
        extra_per_example = self.extra_ratio / (1 - self.extra_ratio)
        while True:
            rng.shuffle(paths)
            for p in paths:
                with gzip.open(p, "rt", encoding="utf-8") as f:
                    for line in f:
                        doc = json.loads(line)
                        keep = self.src_keep.get(doc["src"], 1.0)
                        sents = doc["sents"]
                        for i, (_, r) in enumerate(sents):
                            if not r or rng.random() >= keep:
                                continue
                            ex = make_example(sents, i, rng, self.max_ctx)
                            if ex:
                                buf.append(encode(self.vocab, *ex))
                                if extra and rng.random() < extra_per_example:
                                    buf.append(encode(self.vocab, *next(extra)))
                        if len(buf) >= self.batch * 64:
                            rng.shuffle(buf)
                            batches = [buf[j:j + self.batch] for j in range(0, len(buf) - self.batch + 1, self.batch)]
                            buf = buf[len(batches) * self.batch:]
                            for b in batches:
                                b.sort(key=lambda x: len(x[0]))
                                yield collate(b)


def collate(items):
    width = max(len(x[0]) for x in items)
    out = []
    for j, fill in enumerate((PAD, 0, 0, 0, -100)):
        out.append(torch.tensor([x[j] + [fill] * (width - len(x[j])) for x in items], dtype=torch.long))
    return out


# ---------------------------------------------------------------- モデル

class RMSNorm(nn.Module):
    def __init__(self, dim, eps=1e-6):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(dim))
        self.eps = eps

    def forward(self, x):
        return self.weight * (x.float() * torch.rsqrt(x.float().pow(2).mean(-1, keepdim=True) + self.eps)).type_as(x)


def rope(x, cos, sin):
    x1, x2 = x[..., ::2], x[..., 1::2]
    return torch.stack((x1 * cos - x2 * sin, x1 * sin + x2 * cos), dim=-1).flatten(-2)


class Block(nn.Module):
    def __init__(self, dim, heads, kv_heads, ffn):
        super().__init__()
        self.heads, self.kv_heads, self.hd = heads, kv_heads, dim // heads
        self.n1, self.n2 = RMSNorm(dim), RMSNorm(dim)
        self.q = nn.Linear(dim, dim, bias=False)
        self.kv = nn.Linear(dim, 2 * kv_heads * self.hd, bias=False)
        self.o = nn.Linear(dim, dim, bias=False)
        self.up = nn.Linear(dim, 2 * ffn, bias=False)
        self.down = nn.Linear(ffn, dim, bias=False)

    def forward(self, x, cos, sin, cache=None):
        b, t, _ = x.shape
        h = self.n1(x)
        q = self.q(h).view(b, t, self.heads, self.hd).transpose(1, 2)
        k, v = self.kv(h).view(b, t, 2, self.kv_heads, self.hd).permute(2, 0, 3, 1, 4)
        q, k = rope(q, cos, sin), rope(k, cos, sin)
        if cache is not None:
            if "k" in cache:
                k, v = torch.cat([cache["k"], k], 2), torch.cat([cache["v"], v], 2)
            cache["k"], cache["v"] = k, v
        a = F.scaled_dot_product_attention(q, k, v, is_causal=t > 1 and k.shape[2] == t,
                                           enable_gqa=True)
        x = x + self.o(a.transpose(1, 2).reshape(b, t, -1))
        g, u = self.up(self.n2(x)).chunk(2, -1)
        return x + self.down(F.silu(g) * u)


class AlphaModel(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        d = cfg["dim"]
        self.emb = nn.Embedding(cfg["vocab"], d, padding_idx=PAD)
        self.kana = nn.Embedding(cfg["kana"], d, padding_idx=0)
        hd = cfg["hash_dim"]
        self.hash2 = nn.Embedding(cfg["buckets"] + 1, hd, padding_idx=0)
        self.hash3 = nn.Embedding(cfg["buckets"] + 1, hd, padding_idx=0)
        self.hash_proj = nn.Linear(hd, d, bias=False)
        self.blocks = nn.ModuleList(Block(d, cfg["heads"], cfg["kv_heads"], cfg["ffn"]) for _ in range(cfg["layers"]))
        self.norm = RMSNorm(d)
        hdim = d // cfg["heads"]
        inv = 1.0 / (10000 ** (torch.arange(0, hdim, 2).float() / hdim))
        self.register_buffer("inv_freq", inv, persistent=False)
        self.apply(self._init)
        for blk in self.blocks:  # 残差の出口は層の数に合わせて小さく
            nn.init.normal_(blk.o.weight, std=0.02 / math.sqrt(2 * cfg["layers"]))
            nn.init.normal_(blk.down.weight, std=0.02 / math.sqrt(2 * cfg["layers"]))

    @staticmethod
    def _init(m):
        if isinstance(m, (nn.Linear, nn.Embedding)):
            nn.init.normal_(m.weight, std=0.02)
            if isinstance(m, nn.Embedding) and m.padding_idx is not None:
                with torch.no_grad():
                    m.weight[m.padding_idx].zero_()

    def forward(self, chars, kana, b2, b3, caches=None, start=0):
        x = self.emb(chars) + self.kana(kana) + self.hash_proj(self.hash2(b2) + self.hash3(b3))
        pos = torch.arange(start, start + chars.shape[1], device=chars.device).float()
        f = torch.outer(pos, self.inv_freq)
        cos, sin = f.cos().to(x.dtype), f.sin().to(x.dtype)
        for i, blk in enumerate(self.blocks):
            x = blk(x, cos, sin, None if caches is None else caches[i])
        return self.norm(x)

    def logits(self, h):
        return F.linear(h, self.emb.weight)  # 入力と出力で埋め込みを共有


# ---------------------------------------------------------------- 変換

class Alpha:
    """学習したモデルで読みの文を変換する(評価用。tools/eval_sentence.py の alpha:<フォルダー>)。"""

    def __init__(self, model_dir, device=None):
        self.dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.vocab = Vocab.load(os.path.join(model_dir, "vocab.json"))
        cfg = json.load(open(os.path.join(model_dir, "config.json")))
        self.max_ctx = cfg.get("max_ctx", 128)
        self.model = AlphaModel(cfg)
        self.model.load_state_dict(torch.load(os.path.join(model_dir, "model.pt"), map_location="cpu"))
        self.model.to(self.dev).eval()

    @torch.no_grad()
    def convert(self, context, reading):
        return greedy(self.model, self.vocab, context[-self.max_ctx:] if self.max_ctx else "", reading, self.dev)

    @torch.no_grad()
    def convert_beam(self, context, reading, edges=None, beam=1):
        """edges(tools/lattice.py の辺)を渡すと、出力をラティスの道筋の表記に縛る。"""
        return beam_search(self.model, self.vocab, context[-self.max_ctx:] if self.max_ctx else "", reading, self.dev,
                           edges, beam)


@torch.no_grad()
def greedy(model, vocab, ctx, reading, dev):
    chars, kana, b2, b3, _ = encode(vocab, ctx, reading)
    t = [torch.tensor([x], device=dev) for x in (chars, kana, b2, b3)]
    caches = [{} for _ in model.blocks]
    h = model(*t, caches=caches)
    pos, out = len(chars), []
    z = torch.zeros(1, 1, dtype=torch.long, device=dev)
    for _ in range(2 * len(reading) + 16):
        nxt = int(model.logits(h[:, -1]).argmax(-1))
        if nxt == EOS:
            break
        out.append(nxt)
        h = model(torch.tensor([[nxt]], device=dev), z, z, z, caches=caches, start=pos)
        pos += 1
    return vocab.decode(out)


class LatticeGuard:
    """出力をラティスの道筋に縛る。状態は (位置, 途中の語, 語の中で進んだ文字数) の集まり。
    語彙に無い文字はバイトで出すので、出しかけのバイト列も持つ。"""

    def __init__(self, vocab, edges, n):
        self.vocab, self.n = vocab, n
        self.by_start = {}
        for st, en, w, _ in edges:
            self.by_start.setdefault(st, set()).add((en, w))

    def next_chars(self, states):
        chars = set()
        for pos, w, o in states:
            if w is None:
                chars.update(w2[0] for _, w2 in self.by_start.get(pos, ()))
            else:
                chars.add(w[o])
        return chars

    def advance(self, states, ch):
        nxt = set()
        for pos, w, o in states:
            if w is None:
                for en, w2 in self.by_start.get(pos, ()):
                    if w2[0] == ch:
                        nxt.add((en, None, 0) if len(w2) == 1 else (en, w2, 1))
            elif w[o] == ch:
                nxt.add((pos, None, 0) if o + 1 == len(w) else (pos, w, o + 1))
        return nxt

    def allowed(self, states, pending):
        """次に出せるトークン -> (次の状態, 出しかけのバイト列)。"""
        out = {}
        for ch in self.next_chars(states):
            i = self.vocab.char_id.get(ch)
            if i is not None:
                if not pending:
                    out[i] = (self.advance(states, ch), b"")
                continue
            raw = ch.encode("utf-8")
            if raw.startswith(pending) and len(raw) > len(pending):
                head = raw[:len(pending) + 1]
                out[BYTE0 + head[-1]] = (self.advance(states, ch), b"") if head == raw else (states, head)
        if not pending and (self.n, None, 0) in states:
            out[EOS] = (states, b"")
        return out


@torch.no_grad()
def beam_search(model, vocab, ctx, reading, dev, edges=None, beam=1):
    guard = LatticeGuard(vocab, edges, len(reading)) if edges is not None else None
    chars, kana, b2, b3, _ = encode(vocab, ctx, reading)
    t = [torch.tensor([x], device=dev) for x in (chars, kana, b2, b3)]
    caches = [{} for _ in model.blocks]
    h = model(*t, caches=caches)[:, -1:]
    pos = len(chars)
    hyps = [(0.0, [], {(0, None, 0)}, b"")]  # (点数, 出力, 状態, 出しかけのバイト列)
    best = None
    for _ in range(2 * len(reading) + 16):
        lp = model.logits(h[:, -1]).float().log_softmax(-1)
        cands = []
        for b, (score, out, states, pending) in enumerate(hyps):
            if guard is None:
                top = lp[b].topk(beam + 1)
                nexts = [(int(i), float(v), None, b"") for v, i in zip(top.values, top.indices)]
            else:
                allowed = guard.allowed(states, pending)
                ids = list(allowed)
                vals = lp[b, ids].tolist()
                nexts = [(i, v, *allowed[i]) for i, v in zip(ids, vals)]
            cands.extend((score + v, b, i, st, pd) for i, v, st, pd in nexts)
        cands.sort(key=lambda c: -c[0])
        keep = []
        for score, b, i, st, pd in cands:
            if i == EOS:
                if best is None or score > best[0]:
                    best = (score, hyps[b][1])
            elif len(keep) < beam:
                keep.append((score, b, i, st, pd))
            else:
                break
        if not keep or (best is not None and keep[0][0] <= best[0]):
            break
        idx = torch.tensor([k[1] for k in keep], device=dev)
        for c in caches:
            c["k"], c["v"] = c["k"][idx], c["v"][idx]
        hyps = [(s, hyps[b][1] + [i], st, pd) for s, b, i, st, pd in keep]
        nxt = torch.tensor([[k[2]] for k in keep], device=dev)
        z = torch.zeros_like(nxt)
        h = model(nxt, z, z, z, caches=caches, start=pos)
        pos += 1
    return vocab.decode(best[1] if best is not None else hyps[0][1])


def dev_examples(path, limit, max_ctx):
    """dev の文書から、加工なしの (文脈, 読み, 表記) を 1 文書 1 文ずつ。"""
    rng = random.Random(0)
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            sents = json.loads(line)["sents"]
            ok = [i for i, (_, r) in enumerate(sents) if r]
            if not ok:
                continue
            i = rng.choice(ok)
            ctx = "".join(s.replace("|", "") for s, _ in sents[max(0, i - 8):i])[-max_ctx:]
            out.append((ctx, sents[i][1].replace("|", ""), sents[i][0].replace("|", "")))
            if len(out) >= limit:
                break
    return out


def evaluate(model, vocab, exs, dev):
    model.eval()
    right = sum(greedy(model, vocab, c, r, dev) == s for c, r, s in exs)
    model.train()
    return right / len(exs)


# ---------------------------------------------------------------- 学習

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/alpha")
    ap.add_argument("--out", default="models/alpha-mini")
    ap.add_argument("--examples", type=int, default=10_000_000, help="学習に使う例の数(のべ)")
    ap.add_argument("--layers", type=int, default=24)
    ap.add_argument("--dim", type=int, default=512)
    ap.add_argument("--heads", type=int, default=8)
    ap.add_argument("--kv-heads", type=int, default=2)
    ap.add_argument("--ffn", type=int, default=1408)
    ap.add_argument("--chars", type=int, default=7000)
    ap.add_argument("--buckets", type=int, default=16384)
    ap.add_argument("--hash-dim", type=int, default=128)
    ap.add_argument("--max-ctx", type=int, default=128)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--accum", type=int, default=1, help="1 歩をこの数の小分けで計算する(GPU のメモリが足りないとき)")
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--warmup", type=int, default=1000)
    ap.add_argument("--eval-every", type=int, default=2000)
    ap.add_argument("--dev-size", type=int, default=500, help="dev で評価する文の数")
    ap.add_argument("--ema", type=float, default=0.0, help="重みの移動平均の係数(例: 0.999)。0 で使わない。評価と model.pt は平均の重みになる")
    ap.add_argument("--save-every", type=int, default=2000, help="続きから学習するための保存の間隔")
    ap.add_argument("--keep-from", type=int, default=0, help="この歩数以降は、保存のたびに last-<歩数>.pt を残す(揺れの確認用)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--src-keep", default="kokkai=0.5", help="出典ごとに例を残す割合(例: kokkai=0.5,aozora=1)")
    ap.add_argument("--extra", default="", help="追加のデータ(jsonl)の glob")
    ap.add_argument("--extra-ratio", type=float, default=0.0, help="例のうち追加のデータの割合")
    ap.add_argument("--compile", action="store_true")
    ap.add_argument("--resume", action="store_true", help="<out>/last.pt から続ける")
    ap.add_argument("--start-step", type=int, default=0, help="--resume で、train_state.pt が無いときの歩数")
    args = ap.parse_args()

    dev = "cuda"
    torch.backends.cuda.matmul.allow_tf32 = True
    os.makedirs(args.out, exist_ok=True)
    paths = sorted(glob.glob(os.path.join(args.data, "train-*.jsonl.gz")))
    vpath = os.path.join(args.out, "vocab.json")
    if os.path.exists(vpath):
        vocab = Vocab.load(vpath)
    else:
        vocab = build_vocab(random.Random(0).sample(paths, min(4, len(paths))), args.chars, args.buckets)
        vocab.save(vpath)
    cfg = {"vocab": vocab.size, "kana": len(vocab.kana) + 2, "buckets": args.buckets, "hash_dim": args.hash_dim,
           "dim": args.dim, "layers": args.layers, "heads": args.heads, "kv_heads": args.kv_heads, "ffn": args.ffn,
           "max_ctx": args.max_ctx}
    json.dump(cfg, open(os.path.join(args.out, "config.json"), "w"))
    model = AlphaModel(cfg).to(dev).train()
    n_emb = sum(p.numel() for n, p in model.named_parameters() if n.startswith(("emb", "kana", "hash")))
    n_all = sum(p.numel() for p in model.parameters())
    print(f"文字 {len(vocab.chars)}、かな {len(vocab.kana)}、パラメーター {n_all / 1e6:.1f}M(埋め込み {n_emb / 1e6:.1f}M)",
          flush=True)
    decay = [p for n, p in model.named_parameters() if p.dim() >= 2 and not n.startswith(("kana", "hash2", "hash3"))]
    other = [p for n, p in model.named_parameters() if not (p.dim() >= 2 and not n.startswith(("kana", "hash2", "hash3")))]
    opt = torch.optim.AdamW([{"params": decay, "weight_decay": 0.1}, {"params": other, "weight_decay": 0.0}],
                            lr=args.lr, betas=(0.9, 0.95), fused=True)
    steps = args.examples // args.batch
    step, rewarm, ema_state = 0, None, None
    if args.resume:
        model.load_state_dict(torch.load(os.path.join(args.out, "last.pt"), map_location=dev))
        state_path = os.path.join(args.out, "train_state.pt")
        if os.path.exists(state_path):
            state = torch.load(state_path, map_location=dev)
            opt.load_state_dict(state["opt"])
            step = state["step"]
            ema_state = state.get("ema")
        else:  # 重みしか無いときは、最適化の状態を作り直して続ける
            step = rewarm = args.start_step
        print("続きから:", step, flush=True)

    def lr_at(step):
        if rewarm is not None and step < rewarm + 500:  # 最適化の状態を作り直したので、もう一度ゆっくり上げる
            return lr_base(step) * (step - rewarm + 1) / 500
        return lr_base(step)

    def lr_base(step):
        if step < args.warmup:
            return args.lr * step / args.warmup
        t = (step - args.warmup) / max(1, steps - args.warmup)
        return args.lr * (0.05 + 0.95 * 0.5 * (1 + math.cos(math.pi * min(t, 1.0))))

    ema = None
    if args.ema:
        ema = copy.deepcopy(model).eval().requires_grad_(False)
        if ema_state is not None:
            ema.load_state_dict(ema_state)

    fwd = torch.compile(model, dynamic=True) if args.compile else model
    src_keep = {k: float(v) for k, v in (x.split("=") for x in args.src_keep.split(",") if x)}
    loader = torch.utils.data.DataLoader(Stream(paths, vocab, args.batch // args.accum, step + 1, args.max_ctx, src_keep,
                                                sorted(glob.glob(args.extra)) if args.extra else (), args.extra_ratio),
                                         batch_size=None,
                                         num_workers=args.workers, prefetch_factor=8, persistent_workers=True)
    dev_exs = dev_examples(os.path.join(args.data, "dev-0000.jsonl.gz"), args.dev_size, args.max_ctx)
    best = -1.0
    t0, seen, loss_sum, n_sum = time.time(), 0, 0.0, 0
    batches = iter(loader)
    while step < steps:
        for g in opt.param_groups:
            g["lr"] = lr_at(step)
        for _ in range(args.accum):
            chars, kana, b2, b3, labels = (x.to(dev, non_blocking=True) for x in next(batches))
            with torch.autocast("cuda", dtype=torch.bfloat16):
                h = fwd(chars, kana, b2, b3)
                sel = labels != -100
                loss = F.cross_entropy(model.logits(h[sel]).float(), labels[sel])
            (loss / args.accum).backward()
            seen += int((chars != PAD).sum() + (kana != 0).sum())
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        opt.zero_grad(set_to_none=True)
        if ema is not None:
            with torch.no_grad():
                for e, p in zip(ema.parameters(), model.parameters()):
                    e.lerp_(p, 1 - args.ema)
        step += 1
        if step % 50 == 0:
            loss_sum += loss.item()
            n_sum += 1
        if step % 500 == 0:
            el = time.time() - t0
            print(f"{step}/{steps} 損失 {loss_sum / max(n_sum, 1):.4f} lr {lr_at(step):.2e} {seen / el:.0f} tok/s {el:.0f}s",
                  flush=True)
            loss_sum, n_sum = 0.0, 0
        if step % args.eval_every == 0 or step == steps:
            acc = evaluate(ema if ema is not None else model, vocab, dev_exs, dev)
            print(f"  dev 文正解率 {acc:.1%}", flush=True)
            if acc > best:
                best = acc
                torch.save((ema if ema is not None else model).state_dict(), os.path.join(args.out, "model.pt"))
        if step % args.save_every == 0 or step == steps:
            torch.save(model.state_dict(), os.path.join(args.out, "last.pt"))
            state = {"opt": opt.state_dict(), "step": step}
            if ema is not None:
                state["ema"] = ema.state_dict()
                torch.save(state["ema"], os.path.join(args.out, "ema.pt"))
            torch.save(state, os.path.join(args.out, "train_state.pt"))
            if args.keep_from and step >= args.keep_from:
                torch.save(model.state_dict(), os.path.join(args.out, f"last-{step}.pt"))
                if ema is not None:
                    torch.save(ema.state_dict(), os.path.join(args.out, f"ema-{step}.pt"))
    print(f"wrote {args.out} (dev 最高 {best:.1%})", flush=True)


if __name__ == "__main__":
    main()

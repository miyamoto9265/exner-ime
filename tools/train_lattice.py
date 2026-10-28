"""ラティス型のかな漢字変換モデルを学習する(試作)。

読みの文を1回だけ読み、Mozc の辞書のラティス(tools/lattice.py)の辺ごとに点数を付けて、いちばん良い道筋を選ぶ。
区切りと候補を同時に決める。
  入力: [CLS] 前の文脈(最大 MAX_CTX トークン) [SEP] 読み(1文字 = 1トークン) [SEP]
       --mozc-hint のときは、読みの前に Mozc の第1候補の文(漢字かな混じり)も入れる:
       [CLS] 前の文脈 [SEP] Mozc の第1候補(最大 MAX_HINT トークン) [SEP] 読み [SEP]
       土台のモデルは漢字かな混じりの文で事前学習されているので、かなだけより文の意味をつかみやすい
  辺の点数: 区間の最初と最後の文字の表現から作るベクトル・表記のベクトル(表記のトークン埋め込みの平均)
           + Mozc の語のコストと、1文字をそのまま通す予備の辺かどうかの補正
  学習: semi-Markov CRF。正解の網(同じ表記になる道筋すべて)の確率を上げる
  推論: ビタビ法
土台は sbintuitions/modernbert-ja-70m(MIT)。

使い方: python tools/train_lattice.py --data data/lattice --out models/lattice-v1 [--steps 20000] [--batch 32]
  必要: torch、transformers
"""
import argparse
import glob
import math
import os
import pickle
import random
import sys
import time

import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer, get_linear_schedule_with_warmup

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lattice import FALLBACK_COST  # noqa: E402

BASE = "sbintuitions/modernbert-ja-70m"
MAX_CTX = 48
MAX_WORD_TOKENS = 8
MAX_HINT = 64


class Shard:
    def __init__(self, path):
        with open(path, "rb") as f:
            self.d = pickle.load(f)
        self.n = len(self.d["ctx"])

    def example(self, i):
        d = self.d
        a, b = d["edge_off"][i], d["edge_off"][i + 1]
        sa, sb = d["state_off"][i], d["state_off"][i + 1]
        ta, tb = d["trans_off"][i], d["trans_off"][i + 1]
        return {
            "ctx": d["ctx"][i], "reading": d["reading"][i], "gold": d["gold"][i],
            "start": d["start"][a:b].astype(np.int64), "end": d["end"][a:b].astype(np.int64),
            "word": [d["words"][w] for w in d["word"][a:b]], "cost": d["cost"][a:b].astype(np.float32),
            "gold_pos": d["gold_pos"][sa:sb].astype(np.int64),
            "gold_edge": d["gold_edge"][ta:tb].astype(np.int64),
            "gold_from": d["gold_from"][ta:tb].astype(np.int64), "gold_to": d["gold_to"][ta:tb].astype(np.int64),
        }


class Model(torch.nn.Module):
    def __init__(self, base=BASE):
        super().__init__()
        self.enc = AutoModel.from_pretrained(base)
        d = self.enc.config.hidden_size
        self.span = torch.nn.Sequential(torch.nn.Linear(2 * d, d), torch.nn.GELU(), torch.nn.Linear(d, d))
        self.word_proj = torch.nn.Linear(d, d)
        self.cost_scale = torch.nn.Parameter(torch.zeros(()))
        self.fallback_bias = torch.nn.Parameter(torch.zeros(()))
        self.d = d

    def word_vectors(self, word_ids, word_mask):
        emb = self.enc.embeddings.tok_embeddings(word_ids)  # [W, L, d]
        m = word_mask.unsqueeze(-1).to(emb.dtype)
        return self.word_proj((emb * m).sum(1) / m.sum(1).clamp(min=1))

    def edge_scores(self, batch):
        h = self.enc(input_ids=batch["input_ids"], attention_mask=batch["attention_mask"]).last_hidden_state
        hs = h[batch["edge_b"], batch["edge_s_tok"]]
        he = h[batch["edge_b"], batch["edge_e_tok"]]
        span = self.span(torch.cat([hs, he], -1))
        words = self.word_vectors(batch["word_ids"], batch["word_mask"])[batch["edge_w"]]
        score = (span * words).sum(-1) / math.sqrt(self.d)
        return (score.float() - self.cost_scale.exp() * batch["edge_cost"] / 1000
                + self.fallback_bias * batch["edge_fallback"])


class Collator:
    def __init__(self, tok, mozc_hint=False):
        self.tok = tok
        self.char_cache, self.word_cache = {}, {}
        self.mozc_hint = mozc_hint
        self.mozc = None

    def hint(self, reading):
        """読みを Mozc で変換した第1候補の文。"""
        if self.mozc is None:
            import MeCab
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
            from exner import converter
            self.mozc = MeCab.Tagger("-d " + converter._dict_dir().replace("\\", "\\\\") + " -r " + os.devnull)
        return self.mozc.parse(reading).strip()

    def char_id(self, c):
        if c not in self.char_cache:
            i = self.tok.convert_tokens_to_ids(c)
            self.char_cache[c] = self.tok.unk_token_id if i is None else i
        return self.char_cache[c]

    def word_tokens(self, w):
        if w not in self.word_cache:
            if len(self.word_cache) > 500_000:
                self.word_cache.clear()
            ids = self.tok(w, add_special_tokens=False).input_ids[:MAX_WORD_TOKENS] or [self.tok.unk_token_id]
            self.word_cache[w] = ids
        return self.word_cache[w]

    def __call__(self, exs):
        tok = self.tok
        seqs, offsets = [], []
        for ex in exs:
            ctx = tok(ex["ctx"], add_special_tokens=False).input_ids[-MAX_CTX:] if ex["ctx"] else []
            seq = [tok.cls_token_id] + ctx + [tok.sep_token_id]
            if self.mozc_hint:
                seq += tok(self.hint(ex["reading"]), add_special_tokens=False).input_ids[:MAX_HINT] + [tok.sep_token_id]
            offsets.append(len(seq))
            seq += [self.char_id(c) for c in ex["reading"]] + [tok.sep_token_id]
            seqs.append(seq)
        width = max(map(len, seqs))
        input_ids = torch.full((len(seqs), width), tok.pad_token_id, dtype=torch.long)
        mask = torch.zeros_like(input_ids)
        for i, s in enumerate(seqs):
            input_ids[i, :len(s)] = torch.tensor(s)
            mask[i, :len(s)] = 1
        words, wid = [], {}
        eb, es, ee, ew, ec, ef, src, dst = [], [], [], [], [], [], [], []
        node_base, nodes, edge_base = [], 0, 0
        g_states_base, g_states, g_edge, g_from, g_to, g_pos = [], 0, [], [], [], []
        for b, ex in enumerate(exs):
            n = len(ex["reading"])
            node_base.append(nodes)
            for s, e, w, c in zip(ex["start"], ex["end"], ex["word"], ex["cost"]):
                if w not in wid:
                    wid[w] = len(words)
                    words.append(w)
                eb.append(b)
                es.append(offsets[b] + s)
                ee.append(offsets[b] + e - 1)
                ew.append(wid[w])
                ec.append(min(c, 15000.0))
                ef.append(1.0 if c >= FALLBACK_COST else 0.0)
                src.append(nodes + s)
                dst.append(nodes + e)
            g_states_base.append(g_states)
            g_pos.extend(nodes + p for p in ex["gold_pos"])
            g_edge.extend(edge_base + k for k in ex["gold_edge"])
            g_from.extend(g_states + k for k in ex["gold_from"])
            g_to.extend(g_states + k for k in ex["gold_to"])
            g_states += len(ex["gold_pos"])
            edge_base += len(ex["start"])
            nodes += n + 1
        wt = [self.word_tokens(w) for w in words]
        wl = max(map(len, wt))
        word_ids = torch.full((len(wt), wl), tok.pad_token_id, dtype=torch.long)
        word_mask = torch.zeros_like(word_ids)
        for i, t in enumerate(wt):
            word_ids[i, :len(t)] = torch.tensor(t)
            word_mask[i, :len(t)] = 1
        L = lambda x, dt=torch.long: torch.tensor(x, dtype=dt)  # noqa: E731
        return {
            "input_ids": input_ids, "attention_mask": mask, "word_ids": word_ids, "word_mask": word_mask,
            "edge_b": L(eb), "edge_s_tok": L(es), "edge_e_tok": L(ee), "edge_w": L(ew),
            "edge_cost": L(ec, torch.float32), "edge_fallback": L(ef, torch.float32),
            "edge_src": L(src), "edge_dst": L(dst),
            "node_base": L(node_base), "n": L([len(ex["reading"]) for ex in exs]), "nodes": nodes,
            "g_pos": L(g_pos), "g_edge": L(g_edge), "g_from": L(g_from), "g_to": L(g_to),
            "g_states": g_states, "g_base": L(g_states_base),
        }


def forward_logz(scores, src, dst, order_key, num, start_nodes):
    """有向非巡回グラフの前向き計算。order_key は辺の行き先の位置(この順に処理すれば元の値は確定している)。
    返り値は各頂点の log(そこまでの道筋の点数の exp の合計)。"""
    alpha = torch.full((num,), -1e9, device=scores.device)
    alpha = alpha.index_put((start_nodes,), torch.zeros(len(start_nodes), device=scores.device))
    for t in torch.unique(order_key).tolist():
        idx = (order_key == t).nonzero(as_tuple=True)[0]
        vals = alpha[src[idx]] + scores[idx]
        d = dst[idx]
        m = torch.full((num,), -1e9, device=scores.device).scatter_reduce(0, d, vals.detach(), "amax")
        s = torch.zeros(num, device=scores.device).index_add(0, d, torch.exp(vals - m[d]))
        upd = torch.unique(d)
        alpha = alpha.index_put((upd,), m[upd] + torch.log(s[upd]))
    return alpha


def crf_loss(batch, scores):
    dev = scores.device
    pos_of_node = None  # 頂点の位置 = 頂点の番号 - その文の node_base なので、行き先の位置で順に処理できる
    dst = batch["edge_dst"]
    node_pos = dst - batch["node_base"][batch["edge_b"]]
    alpha = forward_logz(scores, batch["edge_src"], dst, node_pos, batch["nodes"], batch["node_base"])
    logz = alpha[batch["node_base"] + batch["n"]]
    g_pos_of_to = batch["g_pos"][batch["g_to"]] - batch["node_base"][batch["edge_b"][batch["g_edge"]]]
    galpha = forward_logz(scores[batch["g_edge"]], batch["g_from"], batch["g_to"], g_pos_of_to,
                          batch["g_states"], batch["g_base"])
    ends = torch.cat([batch["g_base"][1:], torch.tensor([batch["g_states"]], device=dev)]) - 1
    gold = galpha[ends]
    del pos_of_node
    return (logz - gold).mean()


def viterbi(n, start, end, words, scores):
    best = [-1e18] * (n + 1)
    back = [None] * (n + 1)
    best[0] = 0.0
    order = sorted(range(len(start)), key=lambda k: end[k])
    for k in order:
        s, e = start[k], end[k]
        v = best[s] + scores[k]
        if v > best[e]:
            best[e], back[e] = v, k
    out, p = [], n
    while p > 0 and back[p] is not None:
        k = back[p]
        out.append(words[k])
        p = start[k]
    return "".join(reversed(out))


def kbest(n, start, end, words, scores, k):
    """点数の高い順に、表記の異なる文を k 本まで [(点数, 文)]。各位置で上位 2k の道筋を残す。"""
    keep = 2 * k
    best = [[] for _ in range(n + 1)]   # 位置ごとに [(点数, 辺, 前の位置での順位)]
    best[0] = [(0.0, -1, -1)]
    by_end = [[] for _ in range(n + 1)]
    for j in range(len(start)):
        by_end[end[j]].append(j)
    for e in range(1, n + 1):
        cand = [(b[0] + scores[j], j, r) for j in by_end[e] for r, b in enumerate(best[start[j]])]
        cand.sort(key=lambda x: -x[0])
        best[e] = cand[:keep]
    out, seen = [], set()
    for sc, j, r in best[n]:
        words_rev, p, jj, rr = [], n, j, r
        while jj >= 0:
            words_rev.append(words[jj])
            p = start[jj]
            _, jj, rr = best[p][rr]
        text = "".join(reversed(words_rev))
        if text not in seen:
            seen.add(text)
            out.append((float(sc), text))
            if len(out) == k:
                break
    return out


def to_device(batch, dev):
    return {k: v.to(dev) if torch.is_tensor(v) else v for k, v in batch.items()}


class Stream(torch.utils.data.IterableDataset):
    """学習データを、ばらした順に読み、組み立てたバッチを返し続ける。DataLoader の各プロセスは別のファイルを受け持つ。"""

    def __init__(self, paths, batch_size, seed, tok, mozc_hint=False):
        self.paths, self.batch_size, self.seed, self.tok = paths, batch_size, seed, tok
        self.mozc_hint = mozc_hint

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        wid, nw = (info.id, info.num_workers) if info else (0, 1)
        paths = self.paths[wid::nw] or self.paths
        rng = random.Random(self.seed * 1000 + wid)
        coll = Collator(self.tok, self.mozc_hint)
        while True:
            rng.shuffle(paths)
            for p in paths:
                sh = Shard(p)
                idx = list(range(sh.n))
                rng.shuffle(idx)
                for i in range(0, len(idx) - self.batch_size + 1, self.batch_size):
                    yield coll([sh.example(j) for j in idx[i:i + self.batch_size]])


class Converter:
    """学習したモデルで、読みの文を変換する(評価用。tools/eval_sentence.py から使う)。"""

    def __init__(self, model_dir, device=None):
        from lattice import LatticeBuilder
        with open(os.path.join(model_dir, "base.txt")) as f:
            base = f.read().strip()
        hint = os.path.exists(os.path.join(model_dir, "mozc_hint"))
        self.dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.tok = AutoTokenizer.from_pretrained(model_dir)
        self.coll = Collator(self.tok, hint)
        self.model = Model(base)
        self.model.load_state_dict(torch.load(os.path.join(model_dir, "model.pt"), map_location="cpu"))
        self.model.to(self.dev).eval()
        self.lattice = LatticeBuilder()

    def convert(self, context, reading):
        return self.nbest(context, reading, 1)[0][1]

    def nbest(self, context, reading, k):
        edges = self.lattice.build(reading)
        ex = {"ctx": context, "reading": reading, "gold": "",
              "start": np.array([e[0] for e in edges]), "end": np.array([e[1] for e in edges]),
              "word": [e[2] for e in edges], "cost": np.array([e[3] for e in edges], dtype=np.float32),
              "gold_pos": np.zeros(0, dtype=np.int64), "gold_edge": np.zeros(0, dtype=np.int64),
              "gold_from": np.zeros(0, dtype=np.int64), "gold_to": np.zeros(0, dtype=np.int64)}
        with torch.inference_mode():
            sc = self.model.edge_scores(to_device(self.coll([ex]), self.dev)).float().cpu().numpy()
        out = kbest(len(reading), ex["start"], ex["end"], ex["word"], sc, k)
        return out or [(0.0, reading)]


def evaluate(model, coll, path, dev, limit=1000):
    sh = Shard(path)
    model.eval()
    right = total = 0
    with torch.inference_mode():
        for i in range(0, min(sh.n, limit), 32):
            exs = [sh.example(j) for j in range(i, min(i + 32, sh.n, limit))]
            batch = to_device(coll(exs), dev)
            sc = model.edge_scores(batch).float().cpu().numpy()
            eb = batch["edge_b"].cpu().numpy()
            for b, ex in enumerate(exs):
                k = eb == b
                hyp = viterbi(len(ex["reading"]), ex["start"], ex["end"], ex["word"], sc[k])
                right += hyp == ex["gold"]
                total += 1
    model.train()
    return right / total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/lattice")
    ap.add_argument("--out", default="models/lattice-v1")
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--steps", type=int, default=20000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--eval-every", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6, help="バッチを組み立てるプロセスの数")
    ap.add_argument("--mozc-hint", action="store_true", help="Mozc の第1候補の文も入力に入れる")
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(args.base)
    coll = Collator(tok, args.mozc_hint)
    model = Model(args.base).to(dev).train()
    train = sorted(glob.glob(os.path.join(args.data, "train-*.pkl")))
    dev_path = sorted(glob.glob(os.path.join(args.data, "dev-*.pkl")))[0]
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    sched = get_linear_schedule_with_warmup(opt, int(args.steps * 0.05), args.steps)
    t0, loss_sum = time.perf_counter(), 0.0
    loader = torch.utils.data.DataLoader(Stream(train, args.batch, args.seed, tok, args.mozc_hint), batch_size=None,
                                         num_workers=args.workers, persistent_workers=args.workers > 0,
                                         prefetch_factor=4 if args.workers else None)
    for step, batch in enumerate(loader, 1):
        batch = to_device(batch, dev)
        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
            scores = model.edge_scores(batch)
        loss = crf_loss(batch, scores.float())
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()
        opt.zero_grad(set_to_none=True)
        loss_sum += loss.item()
        if step % 100 == 0:
            print(f"{step}/{args.steps} 損失 {loss_sum / 100:.4f} {time.perf_counter() - t0:.0f}s", flush=True)
            loss_sum = 0.0
        if step % args.eval_every == 0 or step == args.steps:
            print(f"  dev 文正解率 {evaluate(model, coll, dev_path, dev):.1%}", flush=True)
            os.makedirs(args.out, exist_ok=True)
            torch.save(model.state_dict(), os.path.join(args.out, "model.pt"))
        if step >= args.steps:
            break
    tok.save_pretrained(args.out)
    with open(os.path.join(args.out, "base.txt"), "w") as f:
        f.write(args.base)
    if args.mozc_hint:
        open(os.path.join(args.out, "mozc_hint"), "w").close()
    print("wrote", args.out)


if __name__ == "__main__":
    main()

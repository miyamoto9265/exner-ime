"""Werni(推敲方式)の変換モデルを学習する。

Mozc の第1候補(下書き)を漢字かな混じりのまま事前学習済みの encoder に読ませ、Mozc の辞書のラティスの全部の辺に
点数を付けて、ビタビ法で道筋を選び直す。区切りの誤りも語の誤りも「網の中の別の道筋」として同じ仕組みで直す。
1 文字ずつの生成はしない。

  入力: [CLS] 前の文脈 [SEP] 下書き(Mozc の語ごとにトークン化) [SEP] 読み(1 文字 = 1 トークン) [SEP]
        下書きの k 番目の語のトークンと、その語の読みの文字には、同じ「対応の埋め込み」(k)を足す
  辺の点数: 読みの区間の最初と最後の文字の表現 × 表記のベクトル(土台の語彙表の埋め込みの平均)
           + Mozc の語のコスト + 1 文字そのままの辺の補正 + 下書きと同じ辺の補正
  学習: semi-Markov CRF(正解の網全体の確率を上げる。tools/train_lattice.py と同じ)
  データ: data/alpha の train-*.jsonl.gz(tools/train_alpha.py と同じ文の切り出し)。ラティス・正解の網・下書きは
         学習中にその場で作る(前処理のファイルは要らない)。一部の例では、Mozc の 2〜5 位を下書きにして、
         下書きの誤りを直すことを覚えさせる。
土台は sbintuitions/modernbert-ja-310m(MIT)。

使い方: python tools/train_werni.py --data data/alpha --out models/werni-v1 [--base ...] [--steps 20000] [--batch 32]
評価:   python tools/eval_sentence.py --systems werni:models/werni-v1
  必要: torch、transformers(4.48 以上)、mecab-python3、mozcpy
"""
import argparse
import glob
import gzip
import json
import math
import os
import random
import re
import sys
import time

import MeCab
import numpy as np
import torch
from transformers import AutoModel, AutoTokenizer, get_linear_schedule_with_warmup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner import converter  # noqa: E402
from lattice import FALLBACK_COST, LatticeBuilder, add_number_edges, gold_dag, gold_path  # noqa: E402,F401
from train_alpha import END_PUNCT, make_example  # noqa: E402
from train_lattice import crf_loss, forward_logz, kbest, to_device, viterbi  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "cajal"))
import cut as cajal_cut  # noqa: E402

BASE = "sbintuitions/modernbert-ja-310m"
MAX_CTX = 48          # 前の文脈のトークン数(既定。--ctx-tokens で変える)
CTX_CHARS = 64        # 学習の例に付ける前の文脈の文字数(既定。--ctx-chars で変える)
CONFIG = "werni_config.json"  # 文脈の長さなど、変換にも要る設定を学習の出力に残す
MAX_READING = 64      # 読みの文字数の既定の上限(--max-reading で変える。超えた例は使わないか、--split-long で分ける)
MAX_SEG = 64          # 対応の埋め込みの数(下書きの語の数の上限)
MAX_WORD_TOKENS = 8


# ---------------------------------------------------------------- 下書き

class Drafter:
    """Mozc の辞書で読みを変換し、下書きを [(読みの開始, 終了, 表記)] で返す。"""

    def __init__(self):
        self.tagger = MeCab.Tagger("-d " + converter._dict_dir().replace("\\", "\\\\") + " -r " + os.devnull)

    @staticmethod
    def _segments(node):
        segs, pos = [], 0
        while node:
            if node.surface:
                r = node.surface
                w = node.feature if node.stat == MeCab.MECAB_NOR_NODE else r
                segs.append((pos, pos + len(r), w))
                pos += len(r)
            node = node.next
        return segs

    def best(self, reading):
        return self._segments(self.tagger.parseToNode(reading))

    def nth(self, reading, k):
        """k 位(1 始まり)の下書き。k 本も無ければいちばん下の位。"""
        self.tagger.parseNBestInit(reading)
        segs = None
        for _ in range(k):
            node = self.tagger.nextNode()
            if node is None:
                break
            segs = self._segments(node)
        return segs or self.best(reading)


# ---------------------------------------------------------------- 入力の組み立て

def load_hard_pairs(path):
    """取り違えの組の方針(/mnt/project-files/cajal/pairs/pair_policy.json の形)から、label が hard(書き分ける)の組を
    {(読み, 表記): {紛らわしい相手の表記, ...}} にする(両向き)。"""
    conf = {}
    for x in json.load(open(path, encoding="utf-8")):
        if x.get("label") != "hard":
            continue
        conf.setdefault((x["read"], x["a"]), set()).add(x["b"])
        conf.setdefault((x["read"], x["b"]), set()).add(x["a"])
    return conf


def load_soft_pairs(path):
    """取り違えの組の方針(pair_policy.json)のうち label が skip(好みの組、採用しない)のものを、
    (読み, 語) → どちらを出しても正解にする相手の語の集合 で返す。"""
    soft = {}
    for x in json.load(open(path, encoding="utf-8")):
        if x.get("label") != "skip":
            continue
        soft.setdefault((x["read"], x["a"]), set()).add(x["b"])
        soft.setdefault((x["read"], x["b"]), set()).add(x["a"])
    return soft


def add_soft_gold(dag, edges, reading, soft, gold):
    """正解の網の辺のうち、辺の数がいちばん少ない正解の道筋(語をいちばん長く取った区切り)の辺について、
    同じ区間にある「好みの組」の相手の辺も正解として足す。熊本の「本」のように、語の一部になっている字には足さない。
    状態(読みの位置, 正解の表記の位置)は変えず、同じ状態どうしを結ぶ辺を増やすだけなので、
    損失の分子は「正解か、好みの組の相手に置き換えた表記」になる道筋すべての合計になる。"""
    positions, trans = dag
    whole = set(gold_path(edges, len(reading), gold) or ())
    by_span = {}
    for k, (s, e, _, _) in enumerate(edges):
        by_span.setdefault((s, e), []).append(k)
    have, extra = set(trans), []
    for k, a, z in trans:
        if k not in whole:
            continue
        s, e, w, _ = edges[k]
        alts = soft.get((reading[s:e], w))
        if not alts:
            continue
        for k2 in by_span[(s, e)]:
            t = (k2, a, z)
            if edges[k2][2] in alts and t not in have:
                have.add(t)
                extra.append(t)
    return (positions, list(trans) + extra) if extra else dag


class Collator:
    def __init__(self, tok, max_ctx=MAX_CTX, hard_pairs=None):
        self.tok = tok
        self.max_ctx = max_ctx
        self.cache = {}
        self.conf = hard_pairs or {}

    def ids(self, s):
        v = self.cache.get(s)
        if v is None:
            if len(self.cache) > 500_000:
                self.cache.clear()
            v = self.tok(s, add_special_tokens=False).input_ids or [self.tok.unk_token_id]
            self.cache[s] = v
        return v

    def __call__(self, exs):
        tok = self.tok
        seqs, segs_of, offsets = [], [], []
        for ex in exs:
            ctx = self.ids(ex["ctx"])[-self.max_ctx:] if ex["ctx"] else []
            seq = [tok.cls_token_id] + ctx + [tok.sep_token_id]
            seg = [0] * len(seq)
            covered = [0] * len(ex["reading"])
            for k, (s, e, w) in enumerate(ex["draft"][:MAX_SEG], 1):
                t = self.ids(w)
                seq += t
                seg += [k] * len(t)
                for p in range(s, e):
                    covered[p] = k
            seq.append(tok.sep_token_id)
            seg.append(0)
            offsets.append(len(seq))
            seq += [self.ids(c)[0] for c in ex["reading"]] + [tok.sep_token_id]
            seg += covered + [0]
            seqs.append(seq)
            segs_of.append(seg)
        width = max(map(len, seqs))
        input_ids = torch.full((len(seqs), width), tok.pad_token_id, dtype=torch.long)
        align = torch.zeros_like(input_ids)
        mask = torch.zeros_like(input_ids)
        for i, (s, g) in enumerate(zip(seqs, segs_of)):
            input_ids[i, :len(s)] = torch.tensor(s)
            align[i, :len(g)] = torch.tensor(g)
            mask[i, :len(s)] = 1
        words, wid = [], {}
        eb, es, ee, ew, ec, ef, ed, src, dst, free = [], [], [], [], [], [], [], [], [], []
        hn, hp = [], []  # hp: (正解の語, 紛らわしい語) の組(--hard-repel)
        # 紛らわしい負例: 正解の道筋の辺と同じ区間にあり、その語と「書き分ける」組になる別の語の辺(--hard-margin)
        node_base, nodes, edge_base = [], 0, 0
        g_base, g_states, g_edge, g_from, g_to, g_pos = [], 0, [], [], [], []
        # 蒸留: 教師が点数を付けた候補ごとの網(作りは正解の網と同じ)と、教師の確率
        c_base, c_states, c_edge, c_from, c_to, c_pos, c_ex, c_q = [], 0, [], [], [], [], [], []
        for b, ex in enumerate(exs):
            n = len(ex["reading"])
            node_base.append(nodes)
            in_draft = set(ex["draft"])
            # 読みの各文字を覆う辺の数。覆う辺が自分だけの辺(句読点など)はどの道筋も必ず通るので、点数が損失に効かず
            # 際限なく膨らむ(v1-dj-300k の損失の跳ねの原因)。その辺の点数は 0 に固定する
            cover = [0] * n
            for s, e, _, _ in ex["edges"]:
                for p in range(s, e):
                    cover[p] += 1
            gold_at = {}
            if self.conf:
                positions, trans = ex["dag"]
                for k, _, _ in trans:
                    s, e, w, _ = ex["edges"][k]
                    gold_at.setdefault((s, e), set()).add(w)
            for s, e, w, c in ex["edges"]:
                g = gold_at.get((s, e))
                r = ex["reading"][s:e] if g else ""
                hit = [x for x in g if w not in g and w in self.conf.get((r, x), ())] if g else []
                hn.append(1.0 if hit else 0.0)
                if hit:
                    hp.append((hit[0], w))
                free.append(0.0 if all(cover[p] == 1 for p in range(s, e)) else 1.0)
                if w not in wid:
                    wid[w] = len(words)
                    words.append(w)
                eb.append(b)
                es.append(offsets[b] + s)
                ee.append(offsets[b] + e - 1)
                ew.append(wid[w])
                ec.append(min(c, 15000.0))
                ef.append(1.0 if c >= FALLBACK_COST else 0.0)
                ed.append(1.0 if (s, e, w) in in_draft else 0.0)
                src.append(nodes + s)
                dst.append(nodes + e)
            positions, trans = ex["dag"]
            g_base.append(g_states)
            g_pos.extend(nodes + p for p in positions)
            g_edge.extend(edge_base + k for k, _, _ in trans)
            g_from.extend(g_states + a for _, a, _ in trans)
            g_to.extend(g_states + z for _, _, z in trans)
            g_states += len(positions)
            for (cpos, ctrans), q in zip(ex.get("cands", ()), ex.get("tq", ())):
                c_base.append(c_states)
                c_ex.append(b)
                c_q.append(q)
                c_pos.extend(nodes + p for p in cpos)
                c_edge.extend(edge_base + k for k, _, _ in ctrans)
                c_from.extend(c_states + a for _, a, _ in ctrans)
                c_to.extend(c_states + z for _, _, z in ctrans)
                c_states += len(cpos)
            edge_base += len(ex["edges"])
            nodes += n + 1
        for a, z in hp:  # 正解の語が網の別の辺に無いことは無い(正解の道筋の辺)が、念のため語の表に足す
            for x in (a, z):
                if x not in wid:
                    wid[x] = len(words)
                    words.append(x)
        hp = sorted({(wid[a], wid[z]) for a, z in hp})
        wt = [self.ids(w)[:MAX_WORD_TOKENS] for w in words]
        wl = max(map(len, wt))
        word_ids = torch.full((len(wt), wl), tok.pad_token_id, dtype=torch.long)
        word_mask = torch.zeros_like(word_ids)
        for i, t in enumerate(wt):
            word_ids[i, :len(t)] = torch.tensor(t)
            word_mask[i, :len(t)] = 1
        L = lambda x, dt=torch.long: torch.tensor(x, dtype=dt)  # noqa: E731
        return {
            "input_ids": input_ids, "attention_mask": mask, "align": align,
            "word_ids": word_ids, "word_mask": word_mask,
            "edge_b": L(eb), "edge_s_tok": L(es), "edge_e_tok": L(ee), "edge_w": L(ew),
            "edge_cost": L(ec, torch.float32), "edge_fallback": L(ef, torch.float32),
            "edge_draft": L(ed, torch.float32), "edge_free": L(free, torch.float32), "edge_hard": L(hn, torch.float32),
            "hard_pair": L(hp).reshape(-1, 2),
            "edge_src": L(src), "edge_dst": L(dst),
            "node_base": L(node_base), "n": L([len(ex["reading"]) for ex in exs]), "nodes": nodes,
            "g_pos": L(g_pos), "g_edge": L(g_edge), "g_from": L(g_from), "g_to": L(g_to),
            "g_states": g_states, "g_base": L(g_base),
            "c_pos": L(c_pos), "c_edge": L(c_edge), "c_from": L(c_from), "c_to": L(c_to),
            "c_states": c_states, "c_base": L(c_base), "c_ex": L(c_ex), "c_q": L(c_q, torch.float32),
            "n_ex": len(exs),
        }


# ---------------------------------------------------------------- モデル

class Model(torch.nn.Module):
    def __init__(self, base=BASE, draft_bias=0.0):
        super().__init__()
        self.enc = AutoModel.from_pretrained(base)
        d = self.enc.config.hidden_size
        self.align = torch.nn.Embedding(MAX_SEG + 1, d)
        torch.nn.init.zeros_(self.align.weight)  # 最初は土台の入力をそのまま保つ
        self.span = torch.nn.Sequential(torch.nn.Linear(2 * d, d), torch.nn.GELU(), torch.nn.Linear(d, d))
        self.word_proj = torch.nn.Linear(d, d)
        self.cost_scale = torch.nn.Parameter(torch.zeros(()))
        self.fallback_bias = torch.nn.Parameter(torch.zeros(()))
        self.draft_bias = torch.nn.Parameter(torch.tensor(float(draft_bias)))  # 大きく始めると、最初は下書きをそのまま出す
        self.d = d

    def tok_embeddings(self):
        return self.enc.get_input_embeddings()

    def word_vectors(self, word_ids, word_mask):
        emb = self.tok_embeddings()(word_ids)
        m = word_mask.unsqueeze(-1).to(emb.dtype)
        return self.word_proj((emb * m).sum(1) / m.sum(1).clamp(min=1))

    def edge_scores(self, batch, with_raw=False, with_ends=False):
        """辺の点数。with_raw なら (点数, encoder 由来の部分, Mozc のコスト項を抜いた点数) を返す
        (点数の 2 乗の罰則と、コスト無しの損失に使う)。with_ends なら (点数, 辺ごとの [h_start; h_end]) を返す(補正の頭用)。"""
        x = self.tok_embeddings()(batch["input_ids"]) + self.align(batch["align"])
        h = self.enc(inputs_embeds=x, attention_mask=batch["attention_mask"]).last_hidden_state
        hs = h[batch["edge_b"], batch["edge_s_tok"]]
        he = h[batch["edge_b"], batch["edge_e_tok"]]
        span = self.span(torch.cat([hs, he], -1))
        words = self.word_vectors(batch["word_ids"], batch["word_mask"])[batch["edge_w"]]
        score = (span * words).sum(-1).float() / math.sqrt(self.d)
        free = batch.get("edge_free")
        if free is not None:
            score = score * free
        nocost = score + self.fallback_bias * batch["edge_fallback"] + self.draft_bias * batch["edge_draft"]
        out = nocost - self.cost_scale.exp() * batch["edge_cost"] / 1000
        if free is not None:
            out, nocost = out * free, nocost * free
        if with_ends:
            return out, torch.cat([hs, he], -1)
        return (out, score, nocost) if with_raw else out


# ---------------------------------------------------------------- データ

class Builder:
    """(文脈, 読み, 表記) から学習の例を作る。正解の道筋がラティスに無ければ None。"""

    def __init__(self, noisy_draft=0.0, soft_pairs=None):
        self.lattice = LatticeBuilder()
        self.drafter = Drafter()
        self.noisy_draft = noisy_draft
        self.soft = soft_pairs or {}  # 好みの組(--soft-pairs)。学習の例だけに使い、dev の正解は変えない

    def example(self, ctx, reading, gold, rng=None):
        edges = add_number_edges(self.lattice.build(reading))
        dag = gold_dag(edges, len(reading), gold) if gold is not None else ([], [])
        if dag is None:
            return None
        if self.soft and gold is not None:
            dag = add_soft_gold(dag, edges, reading, self.soft, gold)
        if rng is not None and rng.random() < self.noisy_draft:
            draft = self.drafter.nth(reading, rng.randint(2, 5))
        else:
            draft = self.drafter.best(reading)
        return {"ctx": ctx, "reading": reading, "gold": gold, "edges": edges, "dag": dag, "draft": draft}


def split_examples(sents, i, rng, max_ctx, max_reading):
    """sents[i] から (文脈, 読み, 表記) を作り、読みが max_reading 字を超えたら語の切れ目で分ける。
    分けた後ろの断片では、その前の語を文脈に回す。断片の長さは max_reading//2〜max_reading 字で揺らす
    (ちょうど上限の断片ばかりにしないため)。1 語で上限を超える断片は使わない。
    文脈の付け方(12% は文の中の前の部分だけ、それ以外は前の文も足して長さを揺らす)は make_example と同じ。"""
    surf, read = sents[i][0].split("|"), sents[i][1].split("|")
    if len(surf) != len(read):
        return []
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
    if not surf or len("".join(read)) > 96 or len("".join(surf)) > 96:
        return []
    # 語の切れ目で断片に分ける
    chunks, cur, n = [], [], 0
    limit = max_reading if len("".join(read)) <= max_reading else rng.randint(max(1, max_reading // 2), max_reading)
    for w in range(len(surf)):
        k = len(read[w])
        if cur and n + k > limit:
            chunks.append(cur)
            cur, n = [], 0
            limit = rng.randint(max(1, max_reading // 2), max_reading)
        cur.append(w)
        n += k
    if cur:
        chunks.append(cur)
    no_prev = rng.random() < 0.12
    prev = "" if no_prev else "".join(s[0].replace("|", "") for s in sents[max(0, i - 8):i])
    n_ctx = max_ctx if rng.random() < 0.6 else rng.randrange(0, max_ctx + 1)
    out, before = [], head
    for c in chunks:
        surface, reading = "".join(surf[w] for w in c), "".join(read[w] for w in c)
        if surface and len(reading) <= max_reading:
            ctx = before if no_prev else (prev + before)[-n_ctx:] if n_ctx else ""
            out.append((ctx, reading, surface))
        before += surface
    return out


def cajal_examples(doc, i, rng, max_ctx, max_reading, mode, weights):
    """Cajal 形式の文書(tools/cajal/build_data.py の出力)の i 番目の文から (文脈, 読み, 表記) を作る。
    切り方は tools/cajal/cut.py(実入力の長さに合わせ、文節の切れ目で切る)。mode で読みだけを変える:
      mecab = 食い違う語は v3(MeCab) の読み / ojt = OpenJTalk の読み / excl = OpenJTalk の読みで、食い違う語は例に入れない。
    文脈の付け方は split_examples と同じ(12% は文の中の前の部分だけ、それ以外は前の文も足して長さを揺らす)。"""
    sents = doc["sents"]
    surf, read = sents[i][0].split("|"), sents[i][1].split("|")
    cj = doc["cj"][i]
    if len(surf) != len(read):
        return []
    bad = set(cj.get("x", ()))                      # 読みの無い記号など。どの mode でも例に入れない
    if mode == "excl":
        bad |= {int(k) for k in cj.get("alt", {})}
    elif mode == "mecab":
        for k, r in cj.get("alt", {}).items():
            if r:
                read[int(k)] = r
            else:
                bad.add(int(k))
    starts = [c == "1" for c in cj["s"]]
    no_prev = rng.random() < 0.12
    prev = "" if no_prev else "".join(s[0].replace("|", "") for s in sents[max(0, i - 8):i])
    n_ctx = max_ctx if rng.random() < 0.6 else rng.randrange(0, max_ctx + 1)
    out = []
    for head, reading, surface in cajal_cut.cut_sentence(surf, read, rng, weights, max_reading, bad=bad, starts=starts):
        ctx = head if no_prev else (prev + head)[-n_ctx:] if n_ctx else ""
        out.append((ctx, reading, surface))
    return out


# 十・数字の「じゅっ」を「じっ」でも打てるようにする読みの揺らし(--juu-var)。表記に十か数字がある例だけ
NUM_TEN = re.compile(r"[十0-9０-９]")


def load_read_var(path):
    """どちらの読みもある語の表(tools/cajal/read_var.json: [{"surf", "a", "b", "p"}])を 表記 → {読み: (別の読み, 割合)} に。"""
    t = {}
    for x in json.load(open(path, encoding="utf-8")):
        t.setdefault(x["surf"], {})[x["a"]] = (x["b"], x["p"])
        t[x["surf"]][x["b"]] = (x["a"], x["p"])
    return t


def vary_readings(sents, i, rng, table):
    """sents[i] と sents[i+1](split_examples が続けて使うことがある)で、表の語の読みを語の位置ごとに割合で別の読みに替える。
    読みの文字列の部分置換ではなく、表記と読みが両方一致する語だけを替える。替えるものが無ければ sents をそのまま返す。"""
    out = None
    for j in (i, i + 1):
        if j >= len(sents) or not sents[j][1]:
            continue
        sw, rw = sents[j][0].split("|"), sents[j][1].split("|")
        if len(sw) != len(rw):
            continue
        ch = False
        for k, (w, r) in enumerate(zip(sw, rw)):
            alt = table.get(w, {}).get(r)
            if alt and rng.random() < alt[1]:
                rw[k], ch = alt[0], True
        if ch:
            if out is None:
                out = list(sents)
            out[j] = [sents[j][0], "|".join(rw)]
    return out or sents


class Stream(torch.utils.data.IterableDataset):
    def __init__(self, paths, batch, seed, tok, noisy_draft, max_ctx=CTX_CHARS, ctx_tokens=MAX_CTX, resume=None,
                 max_reading=MAX_READING, split_long=False, cajal="", cajal_weights=None, easy_keep=1.0, juu_var=0.0,
                 examples=False, distill_temp=1.0, hard_pairs=None, soft_pairs=None, read_var=None):
        self.read_var = read_var
        self.hard_pairs = hard_pairs
        self.soft_pairs = soft_pairs
        self.examples, self.distill_temp = examples, distill_temp
        self.cajal, self.cajal_weights = cajal, cajal_weights
        self.juu_var = juu_var
        self.easy_keep = easy_keep
        self.paths, self.batch, self.seed, self.tok = paths, batch, seed, tok
        self.noisy_draft, self.max_ctx, self.ctx_tokens = noisy_draft, max_ctx, ctx_tokens
        self.max_reading, self.split_long = max_reading, split_long
        # 再開用: ワーカー番号 → 最後に渡したバッチの (周回, ファイルの順番, 行)。そこまでは読み飛ばす
        self.resume = resume or {}

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        wid, nw = (info.id, info.num_workers) if info else (0, 1)
        # シャードがワーカー数以上ならシャードを分け合う。足りないときは全員が
        # 全シャードを読み、行（文書）を wid::nw で分け合う（同じ文の重複を防ぐ）。
        stride = len(self.paths) < nw
        paths = list(self.paths) if stride else list(self.paths[wid::nw])
        rng = random.Random(self.seed * 1000 + wid)
        builder, coll, buf = Builder(self.noisy_draft, self.soft_pairs), Collator(self.tok, self.ctx_tokens, self.hard_pairs), []
        # ファイルの順番は周回ごとに別の乱数で決める(例の作り方で乱数を使っても、再開時に同じ順番になるように)
        order_rng = random.Random(self.seed * 1000 + wid + 500)
        skip = tuple(self.resume.get(wid, (-1, -1, -1)))
        epoch = 0
        while True:
            order_rng.shuffle(paths)
            for pi, p in enumerate(paths):
                if (epoch, pi) < skip[:2]:
                    continue
                while not os.path.exists(p):  # --file-list: 裏で取り寄せ中のファイルは届くまで待つ
                    time.sleep(10)
                with gzip.open(p, "rt", encoding="utf-8") as f:
                    for li, line in enumerate(f):
                        if stride and li % nw != wid:
                            continue
                        if (epoch, pi, li) <= skip:
                            continue
                        doc = json.loads(line)
                        if self.examples:  # 作り済みの例(tools/distill/make_distill.py)。並びも中身もそのまま使う
                            ex = example_from_record(builder, doc, self.distill_temp)
                            if ex:
                                buf.append(ex)
                            sents = ()
                        else:
                            sents = doc["sents"]
                        reps = doc.get("rep")       # 同音異義語の少ない側を含む文を多めに引く(tools/cajal/homophone.py)
                        hard = doc.get("hard") if self.easy_keep < 1 else None  # 文ごとの難しい語 [[表記, 読み]](tools/cajal/hard_mark.py)
                        must = doc.get("must")      # 組の文を足すファイル(tools/cajal/pair_boost.py): 組の語が変換範囲に入る例だけ使う
                        for i, (_, r) in enumerate(sents):
                            if not r:
                                continue
                            k = reps[i] if reps else 1
                            for _ in range(int(k) + (rng.random() < k - int(k))):
                                # 組の文(must)は、組の語が変換範囲に入る例が出るまで切り方を 4 回まで引き直す
                                for _try in range(4 if must is not None else 1):
                                    # どちらの読みもある語(--read-var)は、例を作るたびに語の位置ごとに読みを割合で替える
                                    sv = vary_readings(sents, i, rng, self.read_var) if self.read_var else sents
                                    exs = (cajal_examples(doc if sv is sents else dict(doc, sents=sv), i, rng, self.max_ctx,
                                                          self.max_reading, self.cajal, self.cajal_weights)
                                           if self.cajal else examples_of(sv, i, rng, self.max_ctx, self.max_reading, self.split_long))
                                    if must is not None:
                                        exs = [ex for ex in exs if any(w in ex[2] and r in ex[1] for w, r in must[i] or ())]
                                        if exs:
                                            break
                                for ex in exs:
                                    # 難しい語が変換範囲に入る例は全部使い、入らない例は easy_keep の割合だけ使う
                                    if hard is not None and not any(w in ex[2] and r in ex[1] for w, r in hard[i]) \
                                            and rng.random() >= self.easy_keep:
                                        continue
                                    if self.juu_var and "じゅっ" in ex[1] and NUM_TEN.search(ex[2]) \
                                            and rng.random() < self.juu_var:
                                        ex = (ex[0], ex[1].replace("じゅっ", "じっ"), ex[2])
                                    ex = builder.example(*ex, rng=rng)
                                    if ex:
                                        buf.append(ex)
                        if len(buf) >= self.batch * 32:
                            rng.shuffle(buf)
                            while len(buf) >= self.batch:
                                b, buf = buf[:self.batch], buf[self.batch:]
                                out = coll(b)
                                out["_pos"] = (wid, epoch, pi, li)
                                yield out
            epoch += 1


def example_from_record(builder, rec, temp=1.0):
    """make_distill.py の 1 行から学習の例を作る。教師の点数があれば、候補ごとの網と教師の確率(温度 temp)を付ける。
    網が作れない候補は捨て、正解(cands[0])を含めて 2 本以上残ったときだけ付ける。"""
    ex = builder.example(rec["ctx"], rec["reading"], rec["gold"])
    if ex is None or "cands" not in rec:
        return ex
    dags, lps = [], []
    for c, lp in zip(rec["cands"], rec["tlp"]):
        d = gold_dag(ex["edges"], len(rec["reading"]), c)
        if d is not None and d[1]:
            dags.append(d)
            lps.append(lp / temp)
        elif not dags:
            return ex  # 正解の網が無い(builder が作れたなら起きないはず)
    if len(dags) >= 2:
        m = max(lps)
        z = sum(math.exp(x - m) for x in lps)
        ex["cands"], ex["tq"] = dags, [math.exp(x - m) / z for x in lps]
    return ex


def examples_of(sents, i, rng, max_ctx, max_reading=MAX_READING, split_long=False):
    """sents[i] から作る学習の例のリスト。split_long なら長い読みを分け、そうでなければ長い例は捨てる。"""
    if split_long:
        return split_examples(sents, i, rng, max_ctx, max_reading)
    ex = make_example(sents, i, rng, max_ctx)
    return [ex] if ex and len(ex[1]) <= max_reading else []


def dev_examples(path, limit, seed=0, max_ctx=CTX_CHARS, max_reading=MAX_READING, split_long=False):
    rng, builder, out = random.Random(seed), Builder(), []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            sents = json.loads(line)["sents"]
            for i, (_, r) in enumerate(sents):
                if r and rng.random() < 0.2:
                    for ex in examples_of(sents, i, rng, max_ctx, max_reading, split_long):
                        ex = builder.example(*ex)
                        if ex:
                            out.append(ex)
                            if len(out) >= limit:
                                return out
    return out


def decode(model, coll, exs, dev, k=1):
    """[[(点数, 文)]]。"""
    batch = to_device(coll(exs), dev)
    sc = model.edge_scores(batch).float().cpu().numpy()
    eb = batch["edge_b"].cpu().numpy()
    out = []
    for b, ex in enumerate(exs):
        sel = eb == b
        st = np.array([e[0] for e in ex["edges"]])
        en = np.array([e[1] for e in ex["edges"]])
        words = [e[2] for e in ex["edges"]]
        if k == 1:
            out.append([(0.0, viterbi(len(ex["reading"]), st, en, words, sc[sel]))])
        else:
            out.append(kbest(len(ex["reading"]), st, en, words, sc[sel], k))
    return out


def best_path(n, edges, scores):
    """点数の合計が最大の道筋を [(読みの開始, 終了, 表記)] で。"""
    best = [-1e18] * (n + 1)
    back = [None] * (n + 1)
    best[0] = 0.0
    for k in sorted(range(len(edges)), key=lambda k: edges[k][1]):
        s, e = edges[k][0], edges[k][1]
        v = best[s] + scores[k]
        if v > best[e]:
            best[e], back[e] = v, k
    out, p = [], n
    while p > 0 and back[p] is not None:
        k = back[p]
        out.append(tuple(edges[k][:3]))
        p = edges[k][0]
    return out[::-1]


def evaluate(model, coll, exs, dev):
    model.eval()
    right = draft_right = 0
    with torch.inference_mode():
        for i in range(0, len(exs), 32):
            chunk = exs[i:i + 32]
            for ex, hyp in zip(chunk, decode(model, coll, chunk, dev)):
                right += hyp[0][1] == ex["gold"]
                draft_right += "".join(w for _, _, w in ex["draft"]) == ex["gold"]
    model.train()
    return right / len(exs), draft_right / len(exs)


def distill_loss(batch, scores):
    """教師の候補の分布 q と、生徒の候補の分布(候補の網の logZ を候補の中で正規化)の交差エントロピー。
    バッチの例の数で割る(教師の点数が付いた例だけが効く)。候補が無いバッチでは 0。"""
    if batch["c_states"] == 0:
        return scores.sum() * 0.0
    dev = scores.device
    pos_of_to = batch["c_pos"][batch["c_to"]] - batch["node_base"][batch["edge_b"][batch["c_edge"]]]
    calpha = forward_logz(scores[batch["c_edge"]], batch["c_from"], batch["c_to"], pos_of_to,
                          batch["c_states"], batch["c_base"])
    ends = torch.cat([batch["c_base"][1:], torch.tensor([batch["c_states"]], device=dev)]) - 1
    lz = calpha[ends]                       # 候補ごとの logZ
    ex = batch["c_ex"]
    m = torch.full((batch["n_ex"],), -1e30, device=dev).scatter_reduce(0, ex, lz, "amax")
    den = torch.zeros(batch["n_ex"], device=dev).index_add(0, ex, (lz - m[ex]).exp()).log() + m
    logp = lz - den[ex]
    return -(batch["c_q"] * logp).sum() / batch["n_ex"]


class Converter:
    """学習したモデルで変換する(tools/eval_sentence.py の werni:<フォルダー> から使う)。"""

    def __init__(self, model_dir, device=None, passes=1, cost_mult=1.0, max_reading=None, heads=None, head_alpha=1.0,
                 head_keep_mass=False):
        """model_dir はフォルダー(model.pt を使う)か、その中の重みのファイル(例: models/x/ema.pt)。
        cost_mult は Mozc のコスト項の倍率(分析用。0 で頭だけの採点)。
        max_reading は読みを分ける上限の字数(既定は学習の設定。--split-long で学習したモデルだけ分ける。0 で分けない)。
        heads は補正の頭(tools/cajal/head_fit.py の heads-C*.pkl)。区間の読みに頭があり、その区間の頭の語の辺が 2 本以上あれば、
        それらの辺に head_alpha × log(K × p(語 | 区間のベクトル)) を足す(K は頭の語の数。一様なら 0 で、ほかの辺の点はそのまま)。"""
        self.passes, self.cost_mult = passes, cost_mult
        self.heads, self.head_alpha, self.head_keep_mass = None, head_alpha, head_keep_mass
        if heads:
            import pickle
            with open(heads, "rb") as f:
                d = pickle.load(f)
            self.head_mu = torch.tensor(d["mu"])
            self.heads = {r: (cls, {w: i for i, w in enumerate(cls)}, torch.tensor(W.astype(np.float32)), torch.tensor(b))
                          for r, (cls, W, b) in d["heads"].items()}
        weights = os.path.join(model_dir, "model.pt")
        if model_dir.endswith(".pt"):
            weights, model_dir = model_dir, os.path.dirname(model_dir)
        with open(os.path.join(model_dir, "base.txt")) as f:
            base = f.read().strip()
        self.dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.tok = AutoTokenizer.from_pretrained(model_dir)
        cfg = {}
        if os.path.exists(os.path.join(model_dir, CONFIG)):
            with open(os.path.join(model_dir, CONFIG)) as f:
                cfg = json.load(f)
        self.ctx_chars = cfg.get("ctx_chars", CTX_CHARS)
        if max_reading is None:
            max_reading = cfg.get("max_reading", 0) if cfg.get("split_long") else 0
        self.max_reading = max_reading
        self.coll = Collator(self.tok, cfg.get("ctx_tokens", MAX_CTX))
        self.model = Model(base)
        self.model.load_state_dict(torch.load(weights, map_location="cpu"))
        self.model.to(self.dev).eval()
        if cost_mult != 1.0:
            with torch.no_grad():
                self.model.cost_scale.fill_(math.log(cost_mult) + float(self.model.cost_scale) if cost_mult > 0 else -30.0)
        self.builder = Builder()

    def convert(self, context, reading):
        return self.nbest(context, reading, 1)[0][1]

    def chunks(self, reading):
        """読みを Mozc の下書きの切れ目で max_reading 字以内の断片に分ける(1 語で超えるものはそのまま)。"""
        if not self.max_reading or len(reading) <= self.max_reading:
            return [reading]
        out, start, last = [], 0, 0
        for s, e, _ in self.builder.drafter.best(reading):
            if e - start > self.max_reading and last > start:
                out.append(reading[start:last])
                start = last
            last = e
        out.append(reading[start:])
        return out

    def nbest(self, context, reading, k):
        """長い読みは断片に分け、前から順に 1 位で確定して文脈に足しながら変換する(最後の断片だけ k 位まで)。"""
        parts = self.chunks(reading)
        head = ""
        for part in parts[:-1]:
            best = self.nbest_one(context + head, part, 1)[0][1]
            head += best
        return [(sc, head + text) for sc, text in self.nbest_one(context + head, parts[-1], k)]

    def nbest_one(self, context, reading, k):
        ex = self.builder.example(context[-self.ctx_chars:] if self.ctx_chars else "", reading, None)
        with torch.inference_mode():
            # 2 回目以降は、前の回の答えを下書きにして読み直す
            for _ in range(self.passes - 1):
                sc = self.model.edge_scores(to_device(self.coll([ex]), self.dev)).float().cpu().numpy()
                path = best_path(len(reading), ex["edges"], sc)
                if not path or path[-1][1] != len(reading):
                    break
                ex = dict(ex, draft=path)
            if self.heads:
                out = self.decode_with_heads(ex, k)
            else:
                out = decode(self.model, self.coll, [ex], self.dev, k)[0]
        return out or [(0.0, reading)]

    def head_bonus(self, ex, ends, sc=None):
        """補正の頭の足し分(辺ごと)。ends は辺ごとの [h_start; h_end]、sc は今の点(辺ごと)。
        sc があれば、頭の語の辺の点の logsumexp が変わらないように足し分をずらす(頭の語どうしの間だけで選び直し、
        かな書きなど頭の外の辺との勝ち負けはなるべく動かさない)。"""
        bonus = torch.zeros(len(ex["edges"]))
        spans = {}
        for k, ed in enumerate(ex["edges"]):
            s, e, w = ed[0], ed[1], ed[2]
            h = self.heads.get(ex["reading"][s:e])
            if h and w in h[1]:
                spans.setdefault((s, e), []).append(k)
        for (s, e), ks in spans.items():
            if len(ks) < 2:
                continue
            cls, idx, W, b = self.heads[ex["reading"][s:e]]
            x = ends[ks[0]].float().cpu() - self.head_mu
            z = W @ (x / (x.norm() + 1e-6)) + b
            if len(cls) == 2:
                z = torch.cat([torch.zeros(1), z])
            lp = torch.log_softmax(z, 0) + math.log(len(cls))
            add = torch.stack([self.head_alpha * lp[idx[ex["edges"][k][2]]] for k in ks])
            if sc is not None and self.head_keep_mass:
                s0 = sc[ks].float()
                add = add - (torch.logsumexp(s0 + add, 0) - torch.logsumexp(s0, 0))
            for k, v in zip(ks, add):
                bonus[k] = v
        return bonus

    def decode_with_heads(self, ex, k):
        return self.decode_batch([ex], k)[0]

    def decode_batch(self, exs, k=1):
        """decode と同じ [[(点数, 文)]]。補正の頭があれば足してから解く。"""
        if not self.heads:
            return decode(self.model, self.coll, exs, self.dev, k)
        batch = to_device(self.coll(exs), self.dev)
        sc, ends = self.model.edge_scores(batch, with_ends=True)
        sc, eb = sc.float().cpu(), batch["edge_b"].cpu().numpy()
        out = []
        for b, ex in enumerate(exs):
            sel = np.nonzero(eb == b)[0]
            s0 = sc[sel]
            s = (s0 + self.head_bonus(ex, ends[torch.as_tensor(sel, device=ends.device)], s0)).numpy()
            st = np.array([e[0] for e in ex["edges"]]); en = np.array([e[1] for e in ex["edges"]])
            words = [e[2] for e in ex["edges"]]
            if k == 1:
                out.append([(0.0, viterbi(len(ex["reading"]), st, en, words, s))])
            else:
                out.append(kbest(len(ex["reading"]), st, en, words, s, k))
        return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(ROOT, "data", "alpha"))
    ap.add_argument("--file-list", default="", help="学習ファイル名の一覧(1 行 1 つ)。あれば glob の代わりに使い、無いファイルは届くまで待つ")
    ap.add_argument("--out", default=os.path.join(ROOT, "models", "werni-v1"))
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--steps", type=int, default=20000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=5e-5)
    ap.add_argument("--head-lr", type=float, default=1e-3, help="新しく足した部分の学習率")
    ap.add_argument("--noisy-draft", type=float, default=0.3, help="Mozc の 2〜5 位を下書きにする割合")
    ap.add_argument("--draft-bias", type=float, default=10.0, help="下書きと同じ辺の補正の初期値")
    ap.add_argument("--eval-every", type=int, default=2000)
    ap.add_argument("--dev-size", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--ctx-tokens", type=int, default=MAX_CTX, help="encoder に入れる前の文脈のトークン数の上限")
    ap.add_argument("--ctx-chars", type=int, default=CTX_CHARS, help="学習の例に付ける前の文脈の文字数の上限")
    ap.add_argument("--max-reading", type=int, default=MAX_READING, help="学習の例の読みの文字数の上限")
    ap.add_argument("--split-long", action="store_true",
                    help="上限を超える読みを語の切れ目で分けて使う(前の部分は文脈へ)。推論でも同じ上限で分ける")
    ap.add_argument("--easy-keep", type=float, default=1.0,
                    help="難しい語(文書の hard)が変換範囲に入らない例を使う割合。1 で全部使う(選ばない)")
    ap.add_argument("--juu-var", type=float, default=0.0,
                    help="表記に十か数字がある例で、読みの「じゅっ」をこの割合で「じっ」に替える(40点 よんじってん 等)")
    ap.add_argument("--read-var", default="",
                    help="どちらの読みもある語の表(tools/cajal/read_var.json)。学習の例で、語ごとの割合で読みをもう一方に替える")
    ap.add_argument("--cajal", default="", choices=["", "mecab", "ojt", "excl"],
                    help="Cajal 形式のデータを Cajal の切り方で使う。値は読みの選び方(cajal_examples を参照)")
    ap.add_argument("--score-reg", type=float, default=0.0,
                    help="encoder 由来の辺の点数の 2 乗の平均に掛ける罰則(点数の膨らみを抑える。例 1e-4)")
    ap.add_argument("--nocost-loss", type=float, default=0.0,
                    help="Mozc のコスト項を抜いた点数での CRF 損失をこの重みで足す(頭に自力で正解を選ばせる)")
    ap.add_argument("--freeze-cost", action="store_true",
                    help="Mozc のコスト項の係数(cost_scale)を学習しない(--nocost-loss と併用。係数を 0 に落として 2 つの損失を一致させる逃げ道を塞ぐ)")
    ap.add_argument("--ema", type=float, default=0.0, help="重みの移動平均(EMA)の減衰。0 で使わない。使うと ema.pt に保存")
    ap.add_argument("--save-every", type=int, default=0, help="この歩数ごとに再開用の train_state.pt を保存。0 で保存しない")
    ap.add_argument("--keep-at", default="", help="この歩数(カンマ区切り)の重みを step<N>-last.pt / step<N>-ema.pt として残す")
    ap.add_argument("--resume", action="store_true", help="--out の train_state.pt があれば、そこから続ける")
    ap.add_argument("--steps-was", type=int, default=0,
                    help="再開時に --steps を延ばしたとき、元の --steps を渡す。学習率が跳ねないよう、再開時点の値から"
                         "新しい終点に向かう直線につなぎ直す(基準の学習率を縮める)")
    ap.add_argument("--fresh-data", action="store_true",
                    help="再開時にデータの読み位置を引き継がない(ファイルを足したときなど。--seed も変えること)")
    ap.add_argument("--examples", action="store_true",
                    help="--data の train-*.jsonl.gz が作り済みの例(tools/distill/make_distill.py の出力)。dev は Cajal 形式のまま")
    ap.add_argument("--distill", type=float, default=0.0,
                    help="教師(genmai)の候補の分布との交差エントロピーをこの重みで足す(--examples で教師の点数がある例だけ)")
    ap.add_argument("--distill-temp", type=float, default=1.0, help="教師の log p を割る温度(大きいほど分布がなだらか)")
    ap.add_argument("--hard-margin", type=float, default=0.0,
                    help="紛らわしい負例(正解の語と「書き分ける」組の同じ区間の別の語)の点数に、損失の計算でだけこの値を足す"
                         "(softmax-margin。正解がその差以上で勝つよう学ばせる)。0 で使わない")
    ap.add_argument("--hard-repel", type=float, default=0.0,
                    help="バッチに出た紛らわしい組の語ベクトルの cos 類似度(0 より大きい分)をこの重みで罰する"
                         "(埋め込みを直接離す)。--hard-pairs が要る")
    ap.add_argument("--hard-pairs", default="", help="取り違えの組の方針 pair_policy.json(label hard の組を使う)")
    ap.add_argument("--soft-pairs", default="",
                    help="取り違えの組の方針 pair_policy.json。label skip(好みの組)は、学習でどちらの語を出しても正解にする。"
                         "dev の正解率の数え方は変えない")
    ap.add_argument("--warmup", type=int, default=-1, help="学習率を 0 から上げる歩数。負なら --steps の 5%%")
    ap.add_argument("--schedule", choices=("linear", "wsd"), default="linear",
                    help="学習率の形。linear: ウォームアップの後 0 まで直線。wsd: ウォームアップ → 一定 → --decay-start から 0 まで(--decay-shape)")
    ap.add_argument("--decay-start", type=int, default=-1,
                    help="wsd で下げ始める歩数。負なら --steps の 9 割。再開のときに変えてもその値で計算し直す")
    ap.add_argument("--decay-shape", choices=("sqrt", "linear"), default="sqrt",
                    help="wsd の下げる区間の形。sqrt: 頂点 ×(1 − √進んだ割合)(Hägele ら 2024)。linear: 直線")
    ap.add_argument("--keep-state-at", default="",
                    help="この歩数(カンマ区切り)の再開用の状態を step<N>-train_state.pt として残す(そこから枝を回すため)")
    ap.add_argument("--init", default="", help="前の学習の重み(model.pt)から始める。データの順を変えるため --seed も変える")
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(args.base)
    hard_pairs = load_hard_pairs(args.hard_pairs) if args.hard_pairs else None
    soft_pairs = load_soft_pairs(args.soft_pairs) if args.soft_pairs else None
    if soft_pairs:
        print(f"好みの組: {len(soft_pairs)} 語(どちらでも正解にする組の両向き)", flush=True)
    if hard_pairs:
        print(f"紛らわしい組: {len(hard_pairs)} 語(書き分ける組の両向き)、余白 {args.hard_margin}", flush=True)
    coll = Collator(tok, args.ctx_tokens)
    model = Model(args.base, args.draft_bias)
    if args.init:
        model.load_state_dict(torch.load(args.init, map_location="cpu"))
    model = model.to(dev).train()
    if args.file_list:  # 全ファイルがそろう前に始める(tools/vast/data_order.py が使う順に取り寄せる)
        train = [os.path.join(args.data, n.strip()) for n in open(args.file_list) if n.strip()]
    else:
        train = sorted(glob.glob(os.path.join(args.data, "train-*.jsonl.gz")))
    dev_exs = dev_examples(sorted(glob.glob(os.path.join(args.data, "dev-*.jsonl.gz")))[0], args.dev_size,
                           max_ctx=args.ctx_chars, max_reading=args.max_reading, split_long=args.split_long)
    enc_params = list(model.enc.parameters())
    enc_ids = {id(p) for p in enc_params}
    if args.freeze_cost:
        model.cost_scale.requires_grad_(False)
    head_params = [p for p in model.parameters() if id(p) not in enc_ids and p.requires_grad]
    opt = torch.optim.AdamW([{"params": enc_params, "lr": args.lr}, {"params": head_params, "lr": args.head_lr}],
                            weight_decay=0.01)
    warmup = lambda steps: args.warmup if args.warmup >= 0 else int(steps * 0.05)
    if args.schedule == "wsd":
        # 倍率は引数だけから決まる(状態には歩数と基準の学習率だけが入る)ので、再開で --steps・--decay-start を変えてよい
        w_n, total = warmup(args.steps), args.steps
        d0 = args.decay_start if args.decay_start >= 0 else int(total * 0.9)

        def wsd(step):
            if step < w_n:
                return step / max(1, w_n)
            if step < d0:
                return 1.0
            frac = min(1.0, (step - d0) / max(1, total - d0))
            return 1.0 - math.sqrt(frac) if args.decay_shape == "sqrt" else 1.0 - frac
        sched = torch.optim.lr_scheduler.LambdaLR(opt, wsd)
        print(f"学習率: WSD(ウォームアップ {w_n} 歩、{d0} 歩から {total} 歩で 0 まで {args.decay_shape} で下げる)", flush=True)
    else:
        sched = get_linear_schedule_with_warmup(opt, warmup(args.steps), args.steps)
    os.makedirs(args.out, exist_ok=True)
    state_path = os.path.join(args.out, "train_state.pt")
    ema = [p.detach().float().clone() for p in model.parameters()] if args.ema else None
    start, best, resume = 0, -1.0, None
    if args.resume and os.path.exists(state_path):
        st = torch.load(state_path, map_location="cpu", weights_only=False)
        model.load_state_dict(st["model"])
        opt.load_state_dict(st["opt"])
        sched.load_state_dict(st["sched"])
        if ema is not None and st.get("ema") is not None:
            for e, v in zip(ema, st["ema"]):
                e.copy_(v)
        start, best, resume = st["step"], st["best"], st["pos"]
        print(f"{start} 歩目から再開(dev 最高 {best:.1%}、読んだ位置 {resume})", flush=True)
        # 保存時の --steps(古い状態には無いので --steps-was を使う)。すでに新しい終点でつないだ状態からの再開なら何もしない
        steps_was = st.get("steps", args.steps_was or args.steps)
        if args.schedule == "wsd":
            for g, b in zip(opt.param_groups, sched.base_lrs):  # 今の引数の形で今の学習率を計算し直す(歩数は進めない)
                g["lr"] = b * sched.lr_lambdas[0](sched.last_epoch)
            print(f"今の学習率 {[g['lr'] for g in opt.param_groups]}", flush=True)
        elif steps_was != args.steps:
            # 元の直線での今の学習率 / 新しい直線での今の学習率 の比で基準を縮め、学習率を連続にする
            warm_old, warm_new = warmup(steps_was), warmup(args.steps)
            f_old = max(0.0, (steps_was - start) / max(1, steps_was - warm_old))
            f_new = max(0.0, (args.steps - start) / max(1, args.steps - warm_new))
            ratio = f_old / f_new if f_new > 0 else 1.0
            sched.base_lrs = [b * ratio for b in sched.base_lrs]
            for g, b in zip(opt.param_groups, sched.base_lrs):
                g["initial_lr"] = b
            sched.step(); sched.last_epoch -= 1  # 新しい基準で今の学習率を計算し直す(歩数は進めない)
            print(f"--steps {steps_was} → {args.steps}: 学習率の基準を {ratio:.3f} 倍にしてつなぐ "
                  f"(今の学習率 {[g['lr'] for g in opt.param_groups]})", flush=True)
        if args.fresh_data and steps_was != args.steps:
            resume = None
            print("データの読み位置は引き継がない(--fresh-data)", flush=True)
    else:
        acc, draft_acc = evaluate(model, coll, dev_exs[:200], dev)
        print(f"学習前 dev {acc:.1%}(下書きのまま {draft_acc:.1%}、{len(dev_exs)} 文中 200 文)", flush=True)
    keep_at = {int(x) for x in args.keep_at.split(",") if x}
    keep_state_at = {int(x) for x in args.keep_state_at.split(",") if x}
    params = list(model.parameters())

    names = [n for n, _ in model.named_parameters()]

    def ema_state():
        sd = model.state_dict()
        return {**sd, **{n: e.to(sd[n].dtype) for n, e in zip(names, ema)}}

    def save(name, sd):
        tmp = os.path.join(args.out, name + ".tmp")
        torch.save(sd, tmp)
        os.replace(tmp, os.path.join(args.out, name))

    cajal_weights = None
    if args.cajal:  # 長さの重みは build_data.py が較正してデータの横に置く。無ければ目標そのまま
        wp = os.path.join(args.data, "cajal_weights.json")
        cajal_weights = json.load(open(wp)) if os.path.exists(wp) else list(cajal_cut.TARGET)
        print(f"Cajal の切り方: 読み={args.cajal} 重み={'較正済み' if os.path.exists(wp) else '目標そのまま'}", flush=True)
    loader = torch.utils.data.DataLoader(Stream(train, args.batch, args.seed, tok, args.noisy_draft,
                                                max_ctx=args.ctx_chars, ctx_tokens=args.ctx_tokens, resume=resume,
                                                max_reading=args.max_reading, split_long=args.split_long,
                                                cajal=args.cajal, cajal_weights=cajal_weights, easy_keep=args.easy_keep,
                                                juu_var=args.juu_var, examples=args.examples,
                                                distill_temp=args.distill_temp, hard_pairs=hard_pairs, soft_pairs=soft_pairs,
                                                read_var=load_read_var(args.read_var) if args.read_var else None),
                                         batch_size=None, num_workers=args.workers,
                                         persistent_workers=args.workers > 0,
                                         prefetch_factor=4 if args.workers else None)
    t0, loss_sum, dl_sum, pos = time.perf_counter(), 0.0, 0.0, dict(resume or {})
    hn_sum, hn_ex, rl_sum = 0.0, 0.0, 0.0
    tok.save_pretrained(args.out)
    with open(os.path.join(args.out, "base.txt"), "w") as f:
        f.write(args.base)
    with open(os.path.join(args.out, CONFIG), "w") as f:
        json.dump({"ctx_tokens": args.ctx_tokens, "ctx_chars": args.ctx_chars, "score_reg": args.score_reg,
                   "nocost_loss": args.nocost_loss, "freeze_cost": args.freeze_cost,
                   "fixed_forced_edges": True, "max_reading": args.max_reading,
                   "split_long": args.split_long, "distill": args.distill, "distill_temp": args.distill_temp,
                   "hard_margin": args.hard_margin, "hard_repel": args.hard_repel, "hard_pairs": os.path.basename(args.hard_pairs),
                   "soft_pairs": os.path.basename(args.soft_pairs)}, f)
    for step, batch in enumerate(loader, start + 1):
        w, *where = batch.pop("_pos")
        pos[w] = tuple(where)
        batch = to_device(batch, dev)
        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
            scores, raw, nocost = model.edge_scores(batch, with_raw=True)
        hard = batch.get("edge_hard")
        if args.hard_margin and hard is not None:
            loss = crf_loss(batch, scores.float() + args.hard_margin * hard)
        else:
            loss = crf_loss(batch, scores.float())
        if args.hard_repel and batch["hard_pair"].numel():
            wv = model.word_vectors(batch["word_ids"], batch["word_mask"]).float()
            hpair = batch["hard_pair"]
            cos = torch.nn.functional.cosine_similarity(wv[hpair[:, 0]], wv[hpair[:, 1]], -1)
            rl = cos.clamp(min=0).mean()
            loss = loss + args.hard_repel * rl
            rl_sum += rl.item()
        if hard is not None and hard.sum() > 0:
            with torch.no_grad():  # 紛らわしい負例の数と、それが一番強い区間での点の差(正解 - 負例)を記録する
                hn_sum += hard.sum().item()
                hn_ex += torch.zeros(batch["n_ex"], device=dev).index_add_(0, batch["edge_b"], hard).gt(0).float().mean().item()
        if args.nocost_loss:
            loss = loss + args.nocost_loss * crf_loss(batch, nocost.float())
        if args.score_reg:
            loss = loss + args.score_reg * raw.float().pow(2).mean()
        if args.distill:
            dl = distill_loss(batch, scores.float())
            loss = loss + args.distill * dl
            dl_sum += dl.item()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()
        opt.zero_grad(set_to_none=True)
        if ema is not None:
            with torch.no_grad():
                torch._foreach_lerp_(ema, [p.detach().float() for p in params], 1.0 - args.ema)
        loss_sum += loss.item()
        if step % 100 == 0:
            extra = f" 蒸留 {dl_sum / 100:.4f}" if args.distill else ""
            if hard_pairs:
                extra += f" 紛らわしい負例 {hn_sum / 100:.1f} 辺/バッチ・含む例 {hn_ex / 100:.1%}"
                if args.hard_repel:
                    extra += f" 組の cos {rl_sum / 100:.3f}"
                hn_sum = hn_ex = rl_sum = 0.0
            print(f"{step}/{args.steps} 損失 {loss_sum / 100:.4f}{extra} {time.perf_counter() - t0:.0f}s", flush=True)
            loss_sum = dl_sum = 0.0
        if step % args.eval_every == 0 or step == args.steps:
            acc, draft_acc = evaluate(model, coll, dev_exs, dev)
            print(f"  dev 文正解率 {acc:.1%}(下書きのまま {draft_acc:.1%})", flush=True)
            save("last.pt", model.state_dict())
            if acc > best:
                best = acc
                save("model.pt", model.state_dict())
                print("  dev の最高を更新したので model.pt に保存", flush=True)
            if ema is not None:
                save("ema.pt", ema_state())
        if step in keep_at:
            save(f"step{step}-last.pt", model.state_dict())
            if ema is not None:
                save(f"step{step}-ema.pt", ema_state())
        if args.save_every and (step % args.save_every == 0 or step == args.steps) or step in keep_state_at:
            state = {"model": model.state_dict(), "opt": opt.state_dict(), "sched": sched.state_dict(), "steps": args.steps,
                     "ema": ema, "step": step, "best": best, "pos": pos}
            if args.save_every and (step % args.save_every == 0 or step == args.steps):
                save("train_state.pt", state)
                with open(os.path.join(args.out, "pos.json"), "w") as f:  # 読んだ位置だけ(再開前にファイルを取り寄せる順を決める)
                    json.dump({"step": step, "pos": {str(k): list(v) for k, v in pos.items()}}, f)
            if step in keep_state_at:
                save(f"step{step}-train_state.pt", state)
        if step >= args.steps:
            break
    if ema is not None:
        # 最後に EMA の重みでも dev を測る(重みを入れ替えて測り、元に戻す)
        raw = {k: v.clone() for k, v in model.state_dict().items()}
        model.load_state_dict(ema_state())
        acc, _ = evaluate(model, coll, dev_exs, dev)
        print(f"  EMA の dev 文正解率 {acc:.1%}", flush=True)
        model.load_state_dict(raw)
    print("wrote", args.out)


if __name__ == "__main__":
    main()

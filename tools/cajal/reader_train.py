"""読みモデルの試作: 文を encoder で読み、語ごとに読みの候補から 1 つ選ぶ。

  python reader_train.py output.jsonl mozcdic_dir outdir [--base sbintuitions/modernbert-ja-30m] [--epochs 3]
正解は Claude の読み(文全体)を lattice.align で語に割り当てたもの。10 文に 1 文を評価用に取り分ける。
"""
import json, sys, argparse, random, time, hashlib, collections, pickle, os
import torch, torch.nn as nn, torch.nn.functional as F
from transformers import AutoTokenizer, AutoModel
from lattice import load_mozc, align, candidates
from ojt_reading import ojt_words

KANA = "ぁあぃいぅうぇえぉおかがきぎくぐけげこごさざしじすずせぜそぞただちぢっつづてでとどなにぬねのはばぱひびぴふぶぷへべぺほぼぽまみむめもゃやゅゆょよらりるれろゎわゐゑをんゔゕゖー"
K2I = {c: i + 1 for i, c in enumerate(KANA)}

def prepare(rows, mozc, extra=None):
    out = []
    for r in rows:
        w = ojt_words(r["text"])
        if not w: continue
        ok, res = align(w, r["claude"], mozc, extra, span=1)
        cands = [candidates(s, o, mozc, extra) for s, o in w]
        out.append({"text": r["text"], "claude": r["claude"], "surf": [s for s, _ in w], "cands": cands,
                    "gold": [k for _, _, k in res] if ok else None})
    return out

class CharTok:
    """文字単位のモデル用: 1 字 = 1 トークンで、位置の対応がずれない。"""
    def __init__(self, base):
        self.t = AutoTokenizer.from_pretrained(base); self.v = self.t.get_vocab()
    def __call__(self, texts, max_length=192, **kw):
        import unicodedata
        rows, offs = [], []
        for x in texts:
            ids, off = [self.t.cls_token_id], [(0, 0)]
            for i, c in enumerate(x[:max_length - 2]):
                if c.isspace(): continue
                ids.append(self.v.get(c, self.v.get(unicodedata.normalize("NFKC", c), self.t.unk_token_id))); off.append((i, i + 1))
            ids.append(self.t.sep_token_id); off.append((0, 0)); rows.append(ids); offs.append(off)
        L = max(map(len, rows)); pad = self.t.pad_token_id
        return {"input_ids": torch.tensor([r + [pad] * (L - len(r)) for r in rows]),
                "attention_mask": torch.tensor([[1] * len(r) + [0] * (L - len(r)) for r in rows]),
                "offset_mapping": torch.tensor([o + [(0, 0)] * (L - len(o)) for o in offs])}

class Reader(nn.Module):
    def __init__(self, base):
        super().__init__()
        self.enc = AutoModel.from_pretrained(base); h = self.enc.config.hidden_size
        self.kemb = nn.Embedding(len(KANA) + 1, 64, padding_idx=0)
        self.gru = nn.GRU(64, 96, batch_first=True, bidirectional=True)
        self.mlp = nn.Sequential(nn.Linear(h + 192 + 192 + 2, 256), nn.GELU(), nn.Linear(256, 1))
    def kana(self, strs):
        L = max(1, max(len(s) for s in strs))
        ids = torch.zeros(len(strs), L, dtype=torch.long)
        for i, s in enumerate(strs):
            for j, c in enumerate(s): ids[i, j] = K2I.get(c, 0)
        x, _ = self.gru(self.kemb(ids)); m = (ids > 0).unsqueeze(-1).float()
        return (x * m).sum(1) / m.sum(1).clamp(min=1)
    def forward(self, tok, batch):
        """各文の、候補が複数ある語について [候補数] の点数を返す。"""
        e = tok([b["text"] for b in batch], return_offsets_mapping=True, padding=True, truncation=True, max_length=192, return_tensors="pt")
        hs = self.enc(input_ids=e["input_ids"], attention_mask=e["attention_mask"]).last_hidden_state
        spans, cstr, flags, owner = [], [], [], []
        for bi, b in enumerate(batch):
            off = e["offset_mapping"][bi].tolist(); p = 0; ti = 0
            pos = []; q = 0
            for s in b["surf"]:
                a = b["text"].find(s, q) if s else q
                if a < 0: a = q
                pos.append((a, a + len(s))); q = a + len(s)
            for wi, (cs, (a, z)) in enumerate(zip(b["cands"], pos)):
                if len(cs) < 2: continue
                idx = [t for t, (x, y) in enumerate(off) if y > x and x < z and y > a]
                if not idx: continue
                v = hs[bi, idx].mean(0)
                for k, c in enumerate(cs):
                    spans.append(v); cstr.append(c); flags.append([float(k == 0), float(k == 1)]); owner.append((bi, wi))
        if not spans: return [], []
        cv = self.kana(cstr)
        # 表記そのものも手がかりにする(字を仮名用の GRU とは別に、ハッシュで埋め込む代わりに OJT の読みを使う)
        first = {}
        for i, o in enumerate(owner):
            first.setdefault(o, i)
        ov = cv[[first[o] for o in owner]]
        sc = self.mlp(torch.cat([torch.stack(spans), cv, ov, torch.tensor(flags)], -1)).squeeze(-1)
        groups = collections.OrderedDict()
        for i, o in enumerate(owner): groups.setdefault(o, []).append(i)
        return list(groups.keys()), [sc[ix] for ix in groups.values()]

def evaluate(model, tok, data, bs=64):
    model.eval(); sent = base = n = wa = wn = fixed = broke = 0; errs = []
    with torch.no_grad():
        for i in range(0, len(data), bs):
            batch = data[i:i + bs]
            keys, scs = model(tok, batch)
            pick = {k: int(s.argmax()) for k, s in zip(keys, scs)}
            for bi, b in enumerate(batch):
                pr = "".join(cs[pick.get((bi, wi), 0)] for wi, cs in enumerate(b["cands"]))
                o = "".join(cs[0] for cs in b["cands"])
                n += 1; sent += pr == b["claude"]; base += o == b["claude"]
                fixed += pr == b["claude"] != (o == b["claude"]) and pr == b["claude"]
                broke += o == b["claude"] and pr != b["claude"]
                if pr != b["claude"] and len(errs) < 400: errs.append({"text": b["text"], "pred": pr, "claude": b["claude"], "ojt": o})
                if b["gold"]:
                    for wi, g in enumerate(b["gold"]):
                        if len(b["cands"][wi]) > 1: wn += 1; wa += pick.get((bi, wi), 0) == g
    model.train()
    return {"n": n, "sent": sent / n, "ojt": base / n, "word_acc": wa / max(wn, 1), "fixed": fixed, "broke": broke}, errs

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("mozc"); ap.add_argument("out")
    ap.add_argument("--base", default="sbintuitions/modernbert-ja-30m"); ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--char", action="store_true"); ap.add_argument("--data"); ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--frac", type=float, default=1.0); ap.add_argument("--bs", type=int, default=32); ap.add_argument("--lr", type=float, default=5e-5)
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); torch.manual_seed(0); random.seed(0)
    cache = a.data or a.out + "/data.pkl"
    if a.threads: torch.set_num_threads(a.threads)
    if os.path.exists(cache): data = pickle.load(open(cache, "rb"))
    else:
        rows = [json.loads(l) for l in open(a.src, encoding="utf-8")]
        data = prepare(rows, load_mozc(a.mozc)); pickle.dump(data, open(cache, "wb"))
    test = [d for d in data if int(hashlib.md5(d["text"].encode()).hexdigest(), 16) % 10 == 0]
    train = [d for d in data if d["gold"] and int(hashlib.md5(d["text"].encode()).hexdigest(), 16) % 10 != 0]
    train = train[:int(len(train) * a.frac)]
    print("train", len(train), "test", len(test), flush=True)
    tok = CharTok(a.base) if a.char else AutoTokenizer.from_pretrained(a.base); model = Reader(a.base)
    opt = torch.optim.AdamW([{"params": model.enc.parameters(), "lr": a.lr},
                             {"params": [p for n, p in model.named_parameters() if not n.startswith("enc.")], "lr": 1e-3}], weight_decay=0.01)
    steps = a.epochs * (len(train) // a.bs); sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=[a.lr, 1e-3], total_steps=steps, pct_start=0.1)
    step = 0; t0 = time.time()
    for ep in range(a.epochs):
        train.sort(key=lambda d: len(d["text"]) + random.random() * 20)
        bat = [train[i:i + a.bs] for i in range(0, len(train) - a.bs + 1, a.bs)]; random.shuffle(bat)
        for batch in bat:
            keys, scs = model(tok, batch)
            if not keys: continue
            loss = sum(F.cross_entropy(s.unsqueeze(0), torch.tensor([batch[bi]["gold"][wi]])) for (bi, wi), s in zip(keys, scs)) / len(keys)
            opt.zero_grad(); loss.backward(); nn.utils.clip_grad_norm_(model.parameters(), 1.0); opt.step(); sched.step(); step += 1
            if step % 50 == 0: print(f"ep {ep} step {step}/{steps} loss {loss.item():.4f} {time.time()-t0:.0f}s", flush=True)
        res, errs = evaluate(model, tok, test); print("EVAL", ep, json.dumps(res), flush=True)
        json.dump(errs, open(a.out + "/errors.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    torch.save({k: v for k, v in model.state_dict().items()}, a.out + "/reader.pt")

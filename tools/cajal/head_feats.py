"""紛らわしい語専用の補正の頭(スレッド「次の学習に入れる工夫を探す」)のための特徴を作る。
入力の pkl は {"recs": [(文脈, 読み, 区間の始め, 終わり, 正解の語)], "want": 読み → 組の語の集合}。
各例を今の重みに通し、区間の両端の encoder 出力 [h_start; h_end](float16)と、組の語ごとの今の点(コスト込み)を保存する。
使い方: python tools/cajal/head_feats.py <weights.pt> <in.pkl> <out の頭> [--device cuda] [--workers N]"""
import argparse, json, math, os, pickle, sys, time
import numpy as np, torch
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import train_werni as T  # noqa: E402


class Recs(torch.utils.data.Dataset):
    def __init__(self, recs, coll, bs):
        self.recs, self.coll, self.bs, self.b = recs, coll, bs, None

    def __len__(self):
        return (len(self.recs) + self.bs - 1) // self.bs

    def __getitem__(self, i):
        if self.b is None:
            self.b = T.Builder()
        chunk = self.recs[i * self.bs:(i + 1) * self.bs]
        exs, keep = [], []
        for j, (c, rd, s, e, w) in enumerate(chunk):
            ex = self.b.example(c[-64:], rd, None)
            if ex is not None:
                exs.append(ex); keep.append(i * self.bs + j)
        return (self.coll(exs) if exs else None), exs, keep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("weights"); ap.add_argument("inp"); ap.add_argument("out")
    ap.add_argument("--device", default="cpu"); ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--batch", type=int, default=64); ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    d = pickle.load(open(a.inp, "rb")); recs, want = d["recs"], d["want"]
    if a.limit:
        recs = recs[:a.limit]
    cv = T.Converter(a.weights, device=a.device)
    model = cv.model
    dl = torch.utils.data.DataLoader(Recs(recs, cv.coll, a.batch), batch_size=None, num_workers=a.workers,
                                     prefetch_factor=4 if a.workers else None)
    raw, meta, t0 = [], [], time.time()
    for bi, (batch, exs, keep) in enumerate(dl):
        if batch is None:
            continue
        batch = {k: (v.to(a.device) if torch.is_tensor(v) else v) for k, v in batch.items()}
        with torch.inference_mode(), torch.autocast(a.device if a.device != "cpu" else "cpu", dtype=torch.bfloat16, enabled=a.device != "cpu"):
            x = model.tok_embeddings()(batch["input_ids"]) + model.align(batch["align"])
            h = model.enc(inputs_embeds=x, attention_mask=batch["attention_mask"]).last_hidden_state
            hs, he = h[batch["edge_b"], batch["edge_s_tok"]], h[batch["edge_b"], batch["edge_e_tok"]]
            sp = model.span(torch.cat([hs, he], -1))
            wv = model.word_vectors(batch["word_ids"], batch["word_mask"])[batch["edge_w"]]
            score = (sp * wv).sum(-1).float() / math.sqrt(model.d) * batch["edge_free"]
            nocost = score + model.fallback_bias * batch["edge_fallback"] + model.draft_bias * batch["edge_draft"]
            outs = ((nocost - model.cost_scale.exp() * batch["edge_cost"] / 1000) * batch["edge_free"]).float().cpu()
        hs, he = hs.float().cpu(), he.float().cpu()
        base = 0
        for ex, ri in zip(exs, keep):
            c, rd, s, e, w = recs[ri]
            r = rd[s:e]
            ks = [k for k, ed in enumerate(ex["edges"]) if ed[0] == s and ed[1] == e]
            cs = {ex["edges"][k][2]: round(float(outs[base + k]), 3) for k in ks if ex["edges"][k][2] in want.get(r, ())}
            if ks and w in cs and len(cs) >= 2:
                k0 = base + ks[0]
                raw.append(torch.cat([hs[k0], he[k0]]).numpy().astype(np.float16))
                meta.append({"r": r, "w": w, "cs": cs})
            base += len(ex["edges"])
        if bi % 200 == 0:
            print(f"{bi * a.batch}/{len(recs)} 保存 {len(meta)} {time.time() - t0:.0f}秒", flush=True)
    np.save(a.out + ".raw.npy", np.stack(raw))
    json.dump(meta, open(a.out + ".meta.json", "w"), ensure_ascii=False)
    print("done", len(meta), f"{time.time() - t0:.0f}秒", flush=True)


if __name__ == "__main__":
    main()

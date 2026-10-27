"""手元で候補を採点する言語モデルを ONNX に書き出し、int8 に量子化する。

使い方: python tools/export_lm.py [--model rinna/japanese-gpt2-small] [--out models/lm]
  --model には、学習したモデルのフォルダー(tools/train_lm.py の出力)も渡せる。
  必要: torch、transformers、onnx、onnxscript、onnxruntime(書き出しのときだけ。配布物には入らない)

グラフは文脈の KV キャッシュを受け取り、返す。候補ごとに文脈を計算し直さないため:
  入力  input_ids [B, S]、past [層, 2, 1, ヘッド, P, 64](文脈。P=0 も可)、targets [B, S]
  出力  logprobs [B, S](各位置で targets のトークンが来る対数確率)、present [層, 2, 1, ヘッド, P+S, 64](B=1 のとき)
各行は右詰めにせず左から詰め、後ろを埋める。埋めた位置は前の位置から見えない(因果マスク)ので、文脈の後ろに
長さの違う候補を並べても結果は変わらない。HF の GPT2 を通さずに計算を書き下ろしているのは、HF のキャッシュの
仕組みが ONNX への書き出しに向かないため。書き出したあと、HF のモデルと同じ値になるかを確かめる。
"""
import argparse
import math
import os
import shutil

import numpy as np
import torch
from huggingface_hub import hf_hub_download
from onnxruntime.quantization import QuantType, quantize_dynamic
from transformers import AutoModelForCausalLM

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CachedGPT2(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.t = model.transformer
        cfg = model.config
        self.heads, self.dim = cfg.n_head, cfg.n_embd // cfg.n_head
        self.eps = cfg.layer_norm_epsilon

    def ln(self, x, mod):
        return torch.nn.functional.layer_norm(x, mod.normalized_shape, mod.weight, mod.bias, self.eps)

    def split(self, x):  # [B, S, E] → [B, H, S, D]
        return x.reshape(x.shape[0], -1, self.heads, self.dim).transpose(1, 2)

    def forward(self, input_ids, past, targets):
        b, s = input_ids.shape[0], input_ids.shape[1]
        p = past.shape[4]
        pos = torch.arange(s, device=input_ids.device) + p
        h = self.t.wte(input_ids) + self.t.wpe(pos)[None]
        new = torch.arange(s, device=h.device)
        causal = new[None, :] <= new[:, None]  # 新しいトークンどうし。文脈はすべて見える
        presents = []
        for i, block in enumerate(self.t.h):
            a = self.ln(h, block.ln_1)
            q, k, v = (a @ block.attn.c_attn.weight + block.attn.c_attn.bias).split(self.heads * self.dim, dim=2)
            q, k, v = self.split(q), self.split(k), self.split(v)
            pk, pv = past[i, 0], past[i, 1]  # [1, H, P, D]。行列積のブロードキャストで使い、候補の数だけ複製しない
            presents.append(torch.stack([torch.cat([pk, k[:1]], dim=2), torch.cat([pv, v[:1]], dim=2)]))
            w = torch.cat([q @ pk.transpose(-1, -2),
                           (q @ k.transpose(-1, -2)).masked_fill(~causal, torch.finfo(q.dtype).min)], dim=-1)
            w = (w / math.sqrt(self.dim)).softmax(-1)
            o = w[..., :p] @ pv + w[..., p:] @ v
            o = o.transpose(1, 2).reshape(b, -1, self.heads * self.dim)
            h = h + o @ block.attn.c_proj.weight + block.attn.c_proj.bias
            m = self.ln(h, block.ln_2)
            m = torch.nn.functional.gelu(m @ block.mlp.c_fc.weight + block.mlp.c_fc.bias, approximate="tanh")
            h = h + m @ block.mlp.c_proj.weight + block.mlp.c_proj.bias
        logits = self.ln(h, self.t.ln_f) @ self.t.wte.weight.T
        logprobs = torch.log_softmax(logits, dim=-1).gather(-1, targets.unsqueeze(-1)).squeeze(-1)
        return logprobs, torch.stack(presents)


CHECK_CONTEXT = "来週の金曜日に、久しぶりに駅前の喫茶店で"
CHECK_CANDS = ["会う", "合う", "遭うことにした"]


def reference(model, sp):
    """HF のモデルで文脈ごと計算した点数(書き出しの前に計算する。書き出したあとはモデルの出力が変わることがある)。"""
    ctx = [1] + sp.encode(CHECK_CONTEXT)
    want = []
    with torch.inference_mode():
        for c in (sp.encode(x) for x in CHECK_CANDS):
            logp = torch.log_softmax(model(input_ids=torch.tensor([ctx + c])).logits[0], -1)
            want.append(float(sum(logp[len(ctx) - 1 + j, t] for j, t in enumerate(c))))
    return want


def check(onnx_path, sp, cfg, want):
    """書き出した ONNX で、文脈を KV キャッシュにしてから候補を採点し、HF の点数との差を返す。"""
    import onnxruntime as ort
    sess = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    ctx = [1] + sp.encode(CHECK_CONTEXT)
    conts = [sp.encode(c) for c in CHECK_CANDS]
    empty = np.zeros((cfg.n_layer, 2, 1, cfg.n_head, 0, cfg.n_embd // cfg.n_head), dtype=np.float32)
    head = np.array([ctx[:-1]], dtype=np.int64)
    _, past = sess.run(None, {"input_ids": head, "past": empty, "targets": np.zeros_like(head)})
    width = 1 + max(map(len, conts))
    ids = np.zeros((len(conts), width), dtype=np.int64)
    tg = np.zeros_like(ids)
    for i, c in enumerate(conts):
        ids[i, :1 + len(c)] = [ctx[-1]] + c
        tg[i, :len(c)] = c
    lp = sess.run(None, {"input_ids": ids, "past": past, "targets": tg})[0]
    got = [float(lp[i, :len(c)].sum()) for i, c in enumerate(conts)]
    print("ONNX", [round(x, 3) for x in got], "HF", [round(x, 3) for x in want])
    return max(abs(a - b) for a, b in zip(got, want))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="rinna/japanese-gpt2-small")
    ap.add_argument("--out", default=os.path.join(ROOT, "models", "lm"))
    ap.add_argument("--per-channel", action="store_true", help="重みを出力チャネルごとに量子化する")
    ap.add_argument("--fp32", action="store_true", help="量子化しない(ファイルは約 4 倍になる)")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    model = AutoModelForCausalLM.from_pretrained(args.model, dtype=torch.float32).eval()
    spiece = os.path.join(args.model, "spiece.model")
    if not os.path.exists(spiece):
        spiece = hf_hub_download(args.model, "spiece.model")
    import sentencepiece as spm
    sp = spm.SentencePieceProcessor(model_file=spiece)
    want = reference(model, sp)
    cfg = model.config
    ids = torch.ones((2, 5), dtype=torch.long)
    past = torch.zeros((cfg.n_layer, 2, 1, cfg.n_head, 3, cfg.n_embd // cfg.n_head))
    fp32 = os.path.join(args.out, "model.fp32.onnx")
    torch.onnx.export(
        CachedGPT2(model), (ids, past, ids), fp32,
        input_names=["input_ids", "past", "targets"], output_names=["logprobs", "present"],
        dynamic_axes={"input_ids": {0: "batch", 1: "seq"}, "targets": {0: "batch", 1: "seq"},
                      "past": {4: "past_seq"}, "logprobs": {0: "batch", 1: "seq"}, "present": {4: "total_seq"}},
        opset_version=17, dynamo=False)
    diff = check(fp32, sp, cfg, want)
    print("fp32 diff", diff)
    if diff > 1e-3:
        raise SystemExit("書き出した ONNX の点数が HF のモデルと合いません")
    out = os.path.join(args.out, "model.onnx")
    if args.fp32:
        shutil.move(fp32, out)
        shutil.copy(spiece, os.path.join(args.out, "spiece.model"))
        print("wrote", args.out, f"{os.path.getsize(out) / 1e6:.0f}MB")
        return
    quantize_dynamic(fp32, out, weight_type=QuantType.QInt8, per_channel=args.per_channel)
    print("int8 diff", check(out, sp, cfg, want))
    for f in os.listdir(args.out):
        if f.startswith("model.fp32"):
            os.remove(os.path.join(args.out, f))
    shutil.copy(spiece, os.path.join(args.out, "spiece.model"))
    print("wrote", args.out, f"{os.path.getsize(out) / 1e6:.0f}MB")


if __name__ == "__main__":
    main()

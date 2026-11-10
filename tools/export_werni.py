"""Werni の重みを、本体(src/exner/werni.py)が読む形にする。encoder と辺の採点を 1 つの ONNX にまとめる。

  入力: input_ids [1, T]、align [1, T]、edge_s [E]、edge_e [E]、word_ids [W, L]、word_mask [W, L]、edge_w [E]
  出力: score [E](encoder 由来の辺の点数。Mozc のコスト項などの足し算は本体側で行う)

出力のフォルダー: model.onnx(float32)、model.int8.onnx(--int8。CPU 用)、model.fp16.onnx(--fp16。GPU 用)、tokenizer.json、werni.json、blind.json(--blind)
使い方: python tools/export_werni.py --model models/v1-dj3-2000k-ema --out models/werni --name v1-dj3-2000k-ema --int8
                                     --blind tools/werni_blind/v1-dj3-2000k.json
  必要: torch、transformers、onnx(--fp16 には onnxconverter-common)、確認には onnxruntime
"""
import argparse
import json
import math
import os
import shutil
import sys

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import train_werni  # noqa: E402


class Scorer(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.m = model

    def forward(self, input_ids, align, edge_s, edge_e, word_ids, word_mask, edge_w):
        m = self.m
        emb = m.tok_embeddings()
        x = emb(input_ids) + m.align(align)
        h = m.enc(inputs_embeds=x, attention_mask=torch.ones_like(input_ids)).last_hidden_state[0]
        span = m.span(torch.cat([h[edge_s], h[edge_e]], -1))
        wm = word_mask.unsqueeze(-1)
        words = m.word_proj((emb(word_ids) * wm).sum(1) / wm.sum(1).clamp(min=1))[edge_w]
        return (span * words).sum(-1) / math.sqrt(m.d)


def sample(tok, reading="きょうはいいてんきですね", ctx="あしたはあめらしい。"):
    """確認用の入力を、学習と同じ Collator で作る。"""
    ex = train_werni.Builder().example(ctx, reading, None)
    b = train_werni.Collator(tok)([ex])
    return (b["input_ids"], b["align"], b["edge_s_tok"], b["edge_e_tok"], b["word_ids"],
            b["word_mask"].float(), b["edge_w"]), ex, b


NAMES = ["input_ids", "align", "edge_s", "edge_e", "word_ids", "word_mask", "edge_w"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="学習の出力のフォルダー(model.pt)か、その中の重みのファイル")
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--fp16", action="store_true", help="GPU 用の float16 版も作る")
    ap.add_argument("--int8", action="store_true",
                    help="CPU 用の int8 版も作る(MatMul の重みだけを動的量子化、出力チャンネルごと。埋め込みはそのまま)")
    ap.add_argument("--opset", type=int, default=17)
    ap.add_argument("--blind", default="", help="学習で見ていない「読み→表記」の一覧(tools/make_werni_blind.py の出力。"
                                                "tools/werni_blind/ にあるもの)。blind.json として一緒に置く")
    args = ap.parse_args()
    weights, d = os.path.join(args.model, "model.pt"), args.model
    if args.model.endswith(".pt"):
        weights, d = args.model, os.path.dirname(args.model)
    with open(os.path.join(d, "base.txt")) as f:
        base = f.read().strip()
    with open(os.path.join(d, train_werni.CONFIG)) as f:
        cfg = json.load(f)
    tok = train_werni.AutoTokenizer.from_pretrained(d)
    model = train_werni.Model(base)
    model.load_state_dict(torch.load(weights, map_location="cpu"))
    model.eval()
    scorer = Scorer(model).eval()
    inputs, ex, batch = sample(tok)
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "model.onnx")
    axes = {"input_ids": {1: "T"}, "align": {1: "T"}, "edge_s": {0: "E"}, "edge_e": {0: "E"},
            "word_ids": {0: "W", 1: "L"}, "word_mask": {0: "W", 1: "L"}, "edge_w": {0: "E"}, "score": {0: "E"}}
    with torch.inference_mode():
        want = scorer(*inputs).numpy()
        torch.onnx.export(scorer, inputs, path, input_names=NAMES, output_names=["score"], dynamic_axes=axes,
                          opset_version=args.opset, dynamo=False)
    files = ["model.onnx"]
    if args.fp16:
        import onnx
        from onnxconverter_common import float16
        m16 = float16.convert_float_to_float16(onnx.load(path), keep_io_types=True)
        # グラフの中の「float に直す」Cast は変換されずに残るので、float16 に書き換える(出力を float に戻す Cast は除く)
        outputs = {o.name for o in m16.graph.output}
        for node in m16.graph.node:
            if node.op_type == "Cast" and node.output[0] not in outputs:
                for a in node.attribute:
                    if a.name == "to" and a.i == onnx.TensorProto.FLOAT:
                        a.i = onnx.TensorProto.FLOAT16
        onnx.save(m16, os.path.join(args.out, "model.fp16.onnx"))
        files.append("model.fp16.onnx")
    if args.int8:
        from onnxruntime.quantization import QuantType, quantize_dynamic
        quantize_dynamic(path, os.path.join(args.out, "model.int8.onnx"), op_types_to_quantize=["MatMul"],
                         weight_type=QuantType.QInt8, per_channel=True)
        files.append("model.int8.onnx")
    shutil.copy(os.path.join(d, "tokenizer.json"), os.path.join(args.out, "tokenizer.json"))
    if args.blind:
        shutil.copy(args.blind, os.path.join(args.out, "blind.json"))
    with open(os.path.join(args.out, "werni.json"), "w", encoding="utf-8") as f:
        json.dump({"name": args.name or os.path.basename(os.path.normpath(d)), "base": base,
                   "ctx_tokens": cfg.get("ctx_tokens", train_werni.MAX_CTX),
                   "ctx_chars": cfg.get("ctx_chars", train_werni.CTX_CHARS),
                   "max_reading": cfg.get("max_reading", 0) if cfg.get("split_long") else 0,
                   "cls": tok.cls_token_id, "sep": tok.sep_token_id, "pad": tok.pad_token_id, "unk": tok.unk_token_id,
                   "cost_scale": float(model.cost_scale), "fallback_bias": float(model.fallback_bias),
                   "draft_bias": float(model.draft_bias)}, f, ensure_ascii=False, indent=1)
    # 確認: PyTorch と同じ点数が出るか。別の長さの入力でも試す
    import onnxruntime as ort
    for name in files:
        s = ort.InferenceSession(os.path.join(args.out, name), providers=["CPUExecutionProvider"])
        worst = 0.0
        for reading, ctx in (("きょうはいいてんきですね", "あしたはあめらしい。"), ("かれはこうえんでこうえんした", ""),
                             ("にわにはにわにわとりがいる", "むかしむかしあるところに、おじいさんとおばあさんがすんでいました。")):
            inp, _, _ = sample(tok, reading, ctx)
            with torch.inference_mode():
                want = scorer(*inp).numpy()
            got = s.run(["score"], {n: v.numpy() for n, v in zip(NAMES, inp)})[0]
            worst = max(worst, float(np.abs(got - want).max()))
        print(f"{name}: {os.path.getsize(os.path.join(args.out, name)) / 1e6:.0f} MB、PyTorch との点数の差 最大 {worst:.4f}")
    print("wrote", args.out)


if __name__ == "__main__":
    main()

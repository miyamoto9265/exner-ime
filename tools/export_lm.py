"""手元で候補を採点する言語モデル(rinna/japanese-gpt2-small)を ONNX に書き出し、int8 に量子化する。

使い方: python tools/export_lm.py      → models/lm/{model.onnx, spiece.model}
  必要: torch、transformers、onnx、onnxscript、onnxruntime(書き出しのときだけ。配布物には入らない)
出力は「各位置で次に来るトークンの対数確率」だけにしてある(語彙全体の logits を返すと重い)。
"""
import os
import shutil

import torch
from huggingface_hub import hf_hub_download
from onnxruntime.quantization import QuantType, quantize_dynamic
from transformers import AutoModelForCausalLM

MODEL = "rinna/japanese-gpt2-small"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "models", "lm")


class NextTokenLogprob(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, input_ids, attention_mask, targets):
        logits = self.model(input_ids=input_ids, attention_mask=attention_mask).logits
        return torch.log_softmax(logits, dim=-1).gather(-1, targets.unsqueeze(-1)).squeeze(-1)


def main():
    os.makedirs(OUT, exist_ok=True)
    model = AutoModelForCausalLM.from_pretrained(MODEL, dtype=torch.float32).eval()
    ids = torch.ones((2, 8), dtype=torch.long)
    tmp = os.path.join(OUT, "model.fp32.onnx")
    torch.onnx.export(
        NextTokenLogprob(model), (ids, torch.ones_like(ids), ids), tmp,
        input_names=["input_ids", "attention_mask", "targets"], output_names=["logprobs"],
        dynamic_axes={n: {0: "batch", 1: "seq"} for n in ("input_ids", "attention_mask", "targets", "logprobs")},
        opset_version=17, dynamo=False)
    quantize_dynamic(tmp, os.path.join(OUT, "model.onnx"), weight_type=QuantType.QInt8)
    for f in os.listdir(OUT):
        if f.startswith("model.fp32"):
            os.remove(os.path.join(OUT, f))
    shutil.copy(hf_hub_download(MODEL, "spiece.model"), os.path.join(OUT, "spiece.model"))
    print("wrote", OUT, f"{os.path.getsize(os.path.join(OUT, 'model.onnx')) / 1e6:.0f}MB")


if __name__ == "__main__":
    main()

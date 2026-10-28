"""手元のモデルが、一定の精度を保ったまま何割の文節を決められるかを測る。

使い方: python tools/eval_local.py <データ> [--model-dir models/lm | --torch rinna/japanese-gpt2-small]
                                    [--target 0.995] [--limit N]
  --torch: ONNX ではなく torch で採点する(GPU があれば使う。HF のモデル名か、学習したモデルのフォルダー)
  データ: tools/make_homophone_data.py の出力(.jsonl)か、hard_cases.json の形([文脈, 読み, 候補, 正解] の配列)
対象は候補が2つ以上あり、正解が候補に入っている文節。正解は元の文の表記。既定では表記ゆれ(見て／みて など、
tools/notation.py)も正解に数える。--strict を付けると、表記まで同じときだけ正解。
文節ごとの採点結果を <データ>.<モデル名>.scores.jsonl に取っておき、2回目からは採点を省く。

出力:
  - Mozc の1位の正解率、手元のモデルの1位の正解率(事前確率の重みごと)
  - 重みごとに、精度が --target 以上になる最小のしきい値と、そのときの「手元で決める割合」
  - 今の設定(local_lm.MARGIN / PRIOR_WEIGHT)での割合・精度、Mozc の1位を壊した数・直した数、
    API に聞かずに済む文の割合
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner import local_lm  # noqa: E402

WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)
MARGINS = [x / 4 for x in range(0, 41)]  # 0〜10


class TorchModel(local_lm.Model):
    """同じ採点を torch で GPU を使って行う(ONNX にする前のモデルや、学習中のモデルを測るため)。
    採点の数字は int8 の ONNX とわずかに違う。"""

    def __init__(self, name):
        import threading
        from collections import OrderedDict

        import sentencepiece as spm
        import torch
        from transformers import AutoModelForCausalLM
        self.torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        spiece = os.path.join(name, "spiece.model")
        if not os.path.exists(spiece):
            from huggingface_hub import hf_hub_download
            spiece = hf_hub_download(name, "spiece.model")
        self.sp = spm.SentencePieceProcessor(model_file=spiece)
        self.model = AutoModelForCausalLM.from_pretrained(name).to(self.device).eval()
        self.priors = OrderedDict()
        self.lock = threading.Lock()

    def continuations(self, ctx, conts):
        return self.logprobs([(ctx, c) for c in conts])

    def logprobs(self, pairs):
        """pairs: [(前の id 列, 採点する id 列)] → 採点する部分の対数確率の和(文脈ごと計算する)。"""
        torch = self.torch
        width = max(len(p) + len(c) for p, c in pairs)
        ids = torch.zeros((len(pairs), width), dtype=torch.long)
        mask = torch.zeros_like(ids)
        for i, (p, c) in enumerate(pairs):
            ids[i, :len(p) + len(c)] = torch.tensor(p + c)
            mask[i, :len(p) + len(c)] = 1
        with torch.inference_mode():
            logits = self.model(input_ids=ids.to(self.device), attention_mask=mask.to(self.device)).logits
        logp = torch.log_softmax(logits.float(), dim=-1)
        out = []
        for i, (p, c) in enumerate(pairs):
            pos = torch.arange(len(p) - 1, len(p) + len(c) - 1, device=self.device)
            out.append(logp[i, pos, torch.tensor(c, device=self.device)].sum().item())
        return out


def load_examples(path):
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            return [{"doc": str(i), "context": ctx, "segments": [{"reading": r, "surface": a, "cands": c}]}
                    for i, (ctx, r, c, a) in enumerate(json.load(f))]
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def score_all(examples, model, cache_path):
    """[(文の番号, Mozc の1位, 正解, 候補, 文脈あり, 文頭から)] を返す。"""
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            return [tuple(json.loads(line)) for line in f]
    rows, t0 = [], time.perf_counter()
    for n, ex in enumerate(examples):
        segs = [(s["reading"], s["cands"]) for s in ex["segments"]]
        for i, s in enumerate(ex["segments"]):
            if len(s["cands"]) < 2 or s["surface"] not in s["cands"]:
                continue
            cands, cond, prior = model.parts(ex["context"], segs, i)
            rows.append((n, s["cands"][0], s["surface"], cands, cond, prior))
        if n % 200 == 199:
            print(f"  {n + 1}/{len(examples)} 文 {time.perf_counter() - t0:.0f}s", file=sys.stderr, flush=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return rows


def decisions(rows, weight):
    """文節ごとに (手元の1位, 1位と2位の差)。"""
    out = []
    for _, _, _, cands, cond, prior in rows:
        s = sorted(((a - weight * b, c) for c, a, b in zip(cands, cond, prior)), reverse=True)
        out.append((s[0][1], s[0][0] - s[1][0]))
    return out


def correct(pred, gold):
    """既定では表記ゆれを正解に数える(tools/notation.py)。--strict なら表記まで同じときだけ。"""
    return pred == gold


def at(rows, dec, margin):
    decided = [(r, top) for r, (top, m) in zip(rows, dec) if m >= margin]
    right = sum(correct(top, r[2]) for r, top in decided)
    return len(decided), right, decided


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("--model-dir", default=local_lm.MODEL_DIR)
    ap.add_argument("--torch", help="torch で採点するモデル(HF のモデル名かフォルダー)")
    ap.add_argument("--target", type=float, default=0.995)
    ap.add_argument("--limit", type=int, default=0, help="先頭から N 文だけ使う")
    ap.add_argument("--strict", action="store_true", help="表記ゆれ(見て／みて など)も外れに数える")
    args = ap.parse_args()
    global correct
    if not args.strict:
        from notation import same_word
        correct = same_word

    examples = load_examples(args.data)
    if args.limit:
        examples = examples[:args.limit]
    if args.torch:
        tag, model = "torch-" + os.path.basename(os.path.normpath(args.torch)), None
    else:
        tag, model = os.path.basename(os.path.abspath(args.model_dir)), None
    cache = f"{args.data}.{tag}.{len(examples)}.scores.jsonl"
    if not os.path.exists(cache):
        model = TorchModel(args.torch) if args.torch else local_lm.Model(args.model_dir)
    rows = score_all(examples, model, cache)
    n = len(rows)
    print(f"データ {args.data}: {len(examples)} 文、対象の文節 {n}"
          f"({'表記まで同じときだけ正解' if args.strict else '表記ゆれも正解に数える'})")
    mozc_ok = [correct(r[1], r[2]) for r in rows]
    print(f"Mozc の1位の正解率 {sum(mozc_ok) / n:.1%}(1位が違う文節 {n - sum(mozc_ok)})")

    print(f"\n重み  1位の正解率  精度{args.target:.1%}以上の最小しきい値  手元で決める割合")
    for w in WEIGHTS:
        dec = decisions(rows, w)
        acc = sum(correct(top, r[2]) for r, (top, _) in zip(rows, dec)) / n
        best = None
        for m in MARGINS:
            k, right, _ = at(rows, dec, m)
            if k and right / k >= args.target:
                best = (m, k)
                break
        cover = f"{best[1] / n:.1%}(しきい値 {best[0]:.2f})" if best else "なし"
        print(f"{w:4.2f}  {acc:10.1%}  {cover}")

    dec = decisions(rows, local_lm.PRIOR_WEIGHT)
    k, right, decided = at(rows, dec, local_lm.MARGIN)
    broke = sum(not correct(top, r[2]) and correct(r[1], r[2]) for r, top in decided)
    fixed = sum(correct(top, r[2]) and not correct(r[1], r[2]) for r, top in decided)
    pending = {r[0] for r, (_, m) in zip(rows, dec) if m < local_lm.MARGIN}
    print(f"\n今の設定(重み {local_lm.PRIOR_WEIGHT}、しきい値 {local_lm.MARGIN}):"
          f" 手元で決める {k}/{n} = {k / n:.1%}、精度 {right / max(k, 1):.2%}")
    print(f"  Mozc の1位を壊した {broke}、直した {fixed}")
    print(f"  API に聞かずに済む文 {1 - len(pending) / len(examples):.1%}")
    misses = [(r, top) for r, top in decided if not correct(top, r[2])]
    if misses:
        print("  手元で決めて外した例:")
        for r, top in misses[:15]:
            print(f"    正解 {r[2]} → {top}(Mozc {r[1]})")


if __name__ == "__main__":
    main()

"""文全体の変換を評価する(文節の区切りも含む)。読みの文を IME と同じ方法で区切って候補を出し、方式ごとに
文節の候補を選んでつないだ文が、正解と完全に一致する割合(文正解率)と、文字誤り率(CER)を出す。

データ:
  - AJIMEE-Bench(data/ext/AJIMEE-Bench/JWTD_v2/v1/evaluation_items.json。azooKey 公開、CC BY-SA 3.0)
    入力はカタカナ、正解は許容解の一覧
  - tools/make_homophone_data.py の出力(.jsonl)。文節の読みをつないだものを入力、元の文を正解とする
方式:
  mozc   … Mozc の1位
  local  … 手元のモデル(local_lm)の1位。どの文節も手元で決める
  mixed  … 手元のモデルで1位と2位の差が --margin 以上なら手元、それ以外は API の1位
  api    … すべての文節を API の1位(IME と同じリクエスト)
  lattice:<フォルダー> … tools/train_lattice.py で学習したラティス型モデル。torch が必要
  gen:<フォルダー> … tools/train_gen.py で学習した生成型モデル(貪欲法)。torch が必要
  genc:<フォルダー> … 同じモデルで、出力を Mozc の辞書のラティスの道筋に縛った貪欲法
  zenz-xsmall / zenz-small / zenz-medium … Zenzai のモデル zenz-v2.5(Miwa-Keita、CC BY-SA 4.0)に、文全体の
           変換を貪欲法で生成させる(辞書による制約や下書きなし。Zenzai 本体の入力の形式に合わせる)。torch が必要
結果は <データ>.sent.<方式>.<モデル名>.jsonl に1文ずつ書くので、2回目からは計算を省く(API の費用もかからない)。

使い方: python tools/eval_sentence.py <データ> [--systems mozc,local,mixed,api] [--model-dir models/lm] [--margin 2]
                                               [--limit N] [--show 10]
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decisions_api  # noqa: E402
from exner import local_lm  # noqa: E402
from exner.converter import Converter  # noqa: E402

AJIMEE = os.path.join(ROOT, "data", "ext", "AJIMEE-Bench", "JWTD_v2", "v1", "evaluation_items.json")


def to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def load(path):
    """[(文脈, 読み, [許容解...])]"""
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            return [(x["context_text"], to_hiragana(x["input"]), x["expected_output"]) for x in json.load(f)]
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            ex = json.loads(line)
            out.append((ex["context"], "".join(s["reading"] for s in ex["segments"]),
                        ["".join(s["surface"] for s in ex["segments"])]))
    return out


def cer(ref, hyp):
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] / max(len(ref), 1)


class Systems:
    def __init__(self, model_dir, margin):
        self.conv = Converter()
        self.model_dir, self.margin = model_dir, margin
        self.model = None
        self.key = None

    def lm(self):
        if self.model is None:
            self.model = local_lm.Model(self.model_dir)
        return self.model

    def local_scores(self, context, segs):
        """文節ごとに、点数の高い順の [(点数, 候補)](候補が1つなら None)。"""
        out = []
        for i, (_, cands) in enumerate(segs):
            if len(cands) < 2:
                out.append(None)
                continue
            s = self.lm().scores(context, segs, i)
            out.append(sorted(((v, c) for c, v in s.items()), reverse=True))
        return out

    def api(self, context, segs, ask):
        if self.key is None:
            self.key = decisions_api.get_key()
            if not self.key:
                raise SystemExit("API キーがありません")
        probs = decisions_api.ask(self.key, context, segs, ask)
        return {i: (max(p, key=p.get) if p else None) for i, p in zip(ask, probs)}

    def zenz(self, size, context, reading):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        if getattr(self, "zenz_size", None) != size:
            name = f"Miwa-Keita/zenz-v2.5-{size}"
            self.zenz_tok = AutoTokenizer.from_pretrained(name)
            device = "cuda" if torch.cuda.is_available() else "cpu"
            self.zenz_model = AutoModelForCausalLM.from_pretrained(name).to(device).eval()
            self.zenz_size = size
        kata = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in reading)
        # ZenzPromptBuilder.candidateEvaluationPrompt(v2): 入力 、文脈 (後ろ 40 文字)、出力 
        prompt = "" + kata + ("" + context[-40:] if context else "") + ""
        ids = self.zenz_tok(prompt, return_tensors="pt").input_ids.to(self.zenz_model.device)
        with torch.inference_mode():
            out = self.zenz_model.generate(ids, max_new_tokens=2 * len(kata) + 8, do_sample=False,
                                           eos_token_id=self.zenz_tok.eos_token_id,
                                           pad_token_id=self.zenz_tok.eos_token_id)
        text = self.zenz_tok.decode(out[0, ids.shape[1]:], skip_special_tokens=True)
        return text.split("")[0].strip()

    def lattice(self, model_dir, context, reading):
        if getattr(self, "lattice_dir", None) != model_dir:
            from train_lattice import Converter as LatticeConverter
            self.lattice_conv = LatticeConverter(model_dir)
            self.lattice_dir = model_dir
        return self.lattice_conv.convert(context[-64:], reading)

    def generator(self, model_dir):
        if getattr(self, "gen_dir", None) != model_dir:
            from train_gen import Generator
            self.gen_model = Generator(model_dir)
            self.gen_dir = model_dir
        return self.gen_model

    def run(self, system, context, reading):
        if system.startswith("gen:"):
            return self.generator(system[4:]).convert(context, reading), []
        if system.startswith("genc:"):
            if not hasattr(self, "lattice_builder"):
                from lattice import LatticeBuilder
                self.lattice_builder = LatticeBuilder()
            edges = self.lattice_builder.build(reading)
            return self.generator(system[5:]).convert_constrained(context, reading, edges), []
        if system.startswith("lattice:"):
            return self.lattice(system[8:], context, reading), []
        if system.startswith("zenz-"):
            return self.zenz(system[5:], context, reading), []
        segs = self.conv.convert([reading])
        pick = [c[0] for _, c in segs]
        if system in ("local", "mixed"):
            ranked = self.local_scores(context, segs)
            ask = []
            for i, r in enumerate(ranked):
                if r is None:
                    continue
                if system == "local" or r[0][0] - r[1][0] >= self.margin:
                    pick[i] = r[0][1]
                else:
                    ask.append(i)
            if ask:
                for i, c in self.api(context, segs, ask).items():
                    pick[i] = c or pick[i]
        elif system == "api":
            ask = [i for i, (_, c) in enumerate(segs) if len(c) >= 2]
            if ask:
                for i, c in self.api(context, segs, ask).items():
                    pick[i] = c or pick[i]
        return "".join(pick), [r for r, _ in segs]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data", nargs="?", default=AJIMEE)
    ap.add_argument("--systems", default="mozc,local,mixed,api")
    ap.add_argument("--model-dir", default=local_lm.MODEL_DIR)
    ap.add_argument("--margin", type=float, default=2.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--show", type=int, default=10, help="外れた例を何件表示するか")
    args = ap.parse_args()

    items = load(args.data)
    if args.limit:
        items = items[:args.limit]
    sysobj = Systems(args.model_dir, args.margin)
    model_tag = os.path.basename(os.path.abspath(args.model_dir))
    print(f"データ {args.data}: {len(items)} 文")
    for system in args.systems.split(","):
        tag = system if system in ("mozc", "api") or system.startswith("zenz-") else f"{system}.{model_tag}"
        if system.startswith(("lattice:", "gen:", "genc:")):
            kind, path = system.split(":", 1)
            tag = kind + "." + os.path.basename(os.path.normpath(path))
        if system == "mixed":
            tag += f".m{args.margin:g}"
        cache = f"{args.data}.sent.{tag}.{len(items)}.jsonl"
        done = []
        if os.path.exists(cache):
            with open(cache, encoding="utf-8") as f:
                done = [json.loads(line) for line in f]
        with open(cache, "a", encoding="utf-8") as out:
            for k in range(len(done), len(items)):
                context, reading, refs = items[k]
                t = time.perf_counter()
                hyp, segs = sysobj.run(system, context, reading)
                r = {"hyp": hyp, "ms": (time.perf_counter() - t) * 1000, "segs": segs}
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
                out.flush()
                done.append(r)
        ok = [r["hyp"] in refs for r, (_, _, refs) in zip(done, items)]
        cers = [min(cer(ref, r["hyp"]) for ref in refs) for r, (_, _, refs) in zip(done, items)]
        ms = sorted(r["ms"] for r in done)
        print(f"  {system:<6} 文正解率 {sum(ok) / len(ok):6.1%}  CER {sum(cers) / len(cers):.4f}  "
              f"1文 中央値 {ms[len(ms) // 2]:.0f}ms")
        shown = 0
        for r, (_, reading, refs), good in zip(done, items, ok):
            if not good and shown < args.show:
                print(f"      × {r['hyp']}\n        正解 {refs[0]}\n        区切り {'／'.join(r['segs'])}")
                shown += 1


if __name__ == "__main__":
    main()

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
  alpha:<フォルダー> … tools/train_alpha.py で学習した Broca-α(貪欲法)。torch が必要
  werni:<フォルダー>[%コスト倍率][@回数] … tools/train_werni.py で学習した Werni(推敲方式)。%0 で Mozc のコスト項を消す、@2 で答えを下書きにもう 1 回読み直す
  exner:<フォルダー>[@cpu|@gpu] … 本体の Werni(src/exner/werni.py。tools/export_werni.py で作った ONNX)。torch は不要。
           IME と同じ経路なので、速さもここで測る(@gpu は DirectML、指定なしは GPU があれば GPU)
  alphab:<フォルダー>@<幅> … Broca-α のビーム探索。alphac: は出力を Mozc のラティスの道筋に縛る
  zenz-xsmall / zenz-small / zenz-medium … Zenzai のモデル zenz-v2.5(Miwa-Keita、CC BY-SA 4.0)に、文全体の
           変換を貪欲法で生成させる(辞書による制約や下書きなし。Zenzai 本体の入力の形式に合わせる)。torch が必要
  zenz-v3.1-small / zenz-v3.2-small … zenz-v3 系(v3.2 は GGUF の Q5_K_M。読み込みに gguf パッケージが要る)。
           v3 の入力の形式で貪欲法
  genmai-90M / genmai-310M … genmai(subdiox、CC BY-SA 4.0)。モデルカードの設定どおり、文脈 500 文字、
           ビーム 5(対数確率の和で並べる)、読みを 、。 で 40 文字以下に区切って順に変換する
結果は <データ>.sent.<方式>.<モデル名>.jsonl に1文ずつ書くので、2回目からは計算を省く(API の費用もかからない)。

使い方: python tools/eval_sentence.py <データ> [--systems mozc,local,mixed,api] [--model-dir models/lm] [--margin 2]
                                               [--limit N] [--show 10]
"""
import argparse
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decisions_api  # noqa: E402
from exner import local_lm  # noqa: E402
from exner.converter import Converter  # noqa: E402

AJIMEE = os.path.join(ROOT, "data", "ext", "AJIMEE-Bench", "JWTD_v2", "v1", "evaluation_items.json")

# 外部の変換モデル: 名前 → (Hugging Face のリポジトリ, GGUF のファイル, 入力の形式, 文脈の文字数, ビーム幅, 区切るか)
EXTERNAL = {
    "zenz-v3.1-small": ("Miwa-Keita/zenz-v3.1-small", None, "v3", 40, 1, False),
    "zenz-v3.2-small": ("Miwa-Keita/zenz-v3.2-small-gguf", "ggml-model-Q5_K_M.gguf", "v3", 40, 1, False),
    "genmai-90M": ("subdiox/genmai-90M", None, "genmai", 500, 5, True),
    "genmai-310M": ("subdiox/genmai-310M", None, "genmai", 500, 5, True),
}
IN_TAG, OUT_TAG, CTX_TAG = "", "", ""


def chunks(kata, limit=40):
    """genmai と同じく、読みを 、。 の後ろで切り、limit 文字以下にまとめる。"""
    out = []
    for p in (p for p in re.split(r"(?<=[、。])", kata) if p):
        if out and len(out[-1]) + len(p) <= limit:
            out[-1] += p
        else:
            out.append(p)
    return out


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

    def external(self, name, context, reading):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        repo, gguf, fmt, ctx_len, beams, split = EXTERNAL[name]
        if getattr(self, "ext_name", None) != name:
            kw = {"gguf_file": gguf} if gguf else {}
            self.ext_tok = AutoTokenizer.from_pretrained(repo, **kw)
            device = "cuda" if torch.cuda.is_available() else "cpu"
            self.ext_model = AutoModelForCausalLM.from_pretrained(repo, **kw).to(device).eval()
            self.ext_eos = self.ext_tok.convert_tokens_to_ids("</s>")
            self.ext_name = name
        kata = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in reading)
        prev = ""
        for part in chunks(kata) if split else [kata]:
            left = (context + prev).replace(" ", "　").replace("\n", "")[-ctx_len:]
            prompt = (CTX_TAG + left if left else "") + IN_TAG + part + OUT_TAG
            # genmai は先頭に <s> を付けて学習している。zenz-v3 に付けると大きく崩れる(AJIMEE で 87.0% → 50.5%)
            ids = self.ext_tok(("<s>" if fmt == "genmai" else "") + prompt, return_tensors="pt",
                               add_special_tokens=False).input_ids.to(self.ext_model.device)
            kw = dict(max_new_tokens=2 * len(part) + 8, do_sample=False, eos_token_id=self.ext_eos,
                      pad_token_id=self.ext_eos, attention_mask=torch.ones_like(ids))
            if beams > 1:
                kw.update(num_beams=beams, length_penalty=0.0, early_stopping=True)
            with torch.inference_mode():
                out = self.ext_model.generate(ids, **kw)
            text = self.ext_tok.decode(out[0, ids.shape[1]:], skip_special_tokens=True)
            prev += text.split("</s>")[0].split(OUT_TAG)[0].replace("　", " ").strip()
        return prev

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
        if system.startswith("alpha:"):
            if getattr(self, "alpha_dir", None) != system[6:]:
                from train_alpha import Alpha
                self.alpha_model, self.alpha_dir = Alpha(system[6:]), system[6:]
            return self.alpha_model.convert(context, reading), []
        if system.startswith(("alphab:", "alphac:")):
            kind, spec = system.split(":", 1)
            path, _, beam = spec.partition("@")
            if getattr(self, "alpha_dir", None) != path:
                from train_alpha import Alpha
                self.alpha_model, self.alpha_dir = Alpha(path), path
            edges = None
            if kind == "alphac":
                if not hasattr(self, "lattice_builder"):
                    from lattice import LatticeBuilder
                    self.lattice_builder = LatticeBuilder()
                from lattice import add_number_edges
                edges = add_number_edges(self.lattice_builder.build(reading))
            return self.alpha_model.convert_beam(context, reading, edges, int(beam or 1)), []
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
        if system.startswith("werni:"):
            if getattr(self, "werni_dir", None) != system[6:]:
                from train_werni import Converter as WerniConverter
                path, _, passes = system[6:].partition("@")  # werni:<フォルダー>@2 で 2 回読み直す
                path, _, cost = path.partition("%")  # werni:<フォルダー>%0.5 で Mozc のコスト項を 0.5 倍(分析用)
                self.werni_model = WerniConverter(path, passes=int(passes or 1), cost_mult=float(cost or 1))
                self.werni_dir = system[6:]
            return self.werni_model.convert(context, reading), []  # 文脈の長さはモデルの設定で切る
        if system.startswith("exner:"):
            if getattr(self, "exner_dir", None) != system[6:]:
                from exner import werni
                path, _, device = system[6:].partition("@")
                self.exner_model = werni.Werni(path, device or "auto")
                self.exner_dir = system[6:]
                print(f"  ({self.exner_model.name} を {self.exner_model.provider} で動かす。"
                      f"最初の 1 回 {self.exner_model.warmup_ms}ms)")
            an = self.exner_model.analyze(context, reading)
            return an.text(), [reading[a:b] for a, b in an.bunsetsu()]
        if system in EXTERNAL:
            return self.external(system, context, reading), []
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
        tag = system if system in ("mozc", "api") or system in EXTERNAL or system.startswith("zenz-") \
            else f"{system}.{model_tag}"
        if system.startswith(("lattice:", "gen:", "genc:", "alpha:", "alphab:", "alphac:", "werni:", "exner:")):
            kind, path = system.split(":", 1)
            path, _, device = path.partition("@") if kind == "exner" else (path, "", "")
            tag = kind + "." + os.path.basename(os.path.normpath(path)) + ("-" + device if device else "")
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
              f"1文 中央値 {ms[len(ms) // 2]:.0f}ms  p95 {ms[int(len(ms) * 0.95)]:.0f}ms")
        shown = 0
        for r, (_, reading, refs), good in zip(done, items, ok):
            if not good and shown < args.show:
                print(f"      × {r['hyp']}\n        正解 {refs[0]}\n        区切り {'／'.join(r['segs'])}")
                shown += 1


if __name__ == "__main__":
    main()

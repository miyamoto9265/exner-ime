"""手元の小さな言語モデル(rinna/japanese-gpt2-small を int8 の ONNX にしたもの)で候補を採点する。

採点: log P(候補 + 後ろの文節 | 前の文脈) - PRIOR_WEIGHT * log P(候補 | 文頭)。
後ろの項で、文脈に関係なくよく出る語を割り引く。1位と2位の差が MARGIN 以上なら、その文節は手元で決める。
モデルは tools/export_lm.py で models/lm/ に作る。無いときや読み込み中は何も決めない(API に任せる)。
"""
import logging
import math
import os
import threading
from collections import OrderedDict

from .config import resource_path

log = logging.getLogger(__name__)
MODEL_DIR = resource_path("models", "lm")
MARGIN = 2.0
# 1(そのままの PMI)だと「帰納」「云いました」のような珍しい表記を持ち上げすぎる。
# 0.5 なら hard_cases.json と入力の記録の計 145 文節で、手元で決めた 87 件のうち 86 件が正解だった
PRIOR_WEIGHT = 0.5
# 採点する候補の数の上限(上から。converter.Candidates.scored 件まで)。
# dev で 12 にしても手元で決める割合・精度は変わらず、採点の時間だけが増えた
MAX_CANDS = 8
MAX_CONTEXT = 64   # 前の文脈として使うトークン数
BOS = 1


class Candidates(list):
    """1つの文節の候補(converter が作る)。scored: 手元のモデルが採点する数(Mozc の上位とひらがな・カタカナ)。"""

    def __init__(self, items=(), scored=None):
        super().__init__(items)
        self.scored = len(self) if scored is None else scored


def scored(cands):
    """採点する候補。辞書から足した珍しい候補まで採点すると、紛らわしい候補が増えて手元で決められる文節が減る。"""
    return cands[:min(MAX_CANDS, getattr(cands, "scored", MAX_CANDS))]


class Probs(dict):
    """手元のモデルが決めた文節の {候補: 確率}。元の1位を残す確信度の条件はかけない。"""
    local = True


class Model:
    def __init__(self, model_dir=MODEL_DIR):
        import numpy as np
        import onnxruntime as ort
        import sentencepiece as spm
        self.np = np
        self.sp = spm.SentencePieceProcessor(model_file=os.path.join(model_dir, "spiece.model"))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(4, os.cpu_count() or 1)
        self.session = ort.InferenceSession(os.path.join(model_dir, "model.onnx"), opts,
                                            providers=["CPUExecutionProvider"])
        self.priors = OrderedDict()  # 候補 → log P(候補 | 文頭)。文脈によらないので取っておく
        self.lock = threading.Lock()

    def encode(self, text):
        return self.sp.encode(text)

    def logprobs(self, pairs):
        """pairs: [(前の id 列, 採点する id 列)] → 採点する部分の対数確率の和。"""
        np = self.np
        width = max(len(p) + len(c) for p, c in pairs)
        ids = np.zeros((len(pairs), width), dtype=np.int64)
        mask = np.zeros_like(ids)
        targets = np.zeros_like(ids)
        for i, (p, c) in enumerate(pairs):
            seq = p + c
            ids[i, :len(seq)] = seq
            mask[i, :len(seq)] = 1
            targets[i, :len(seq) - 1] = seq[1:]
        out = self.session.run(None, {"input_ids": ids, "attention_mask": mask, "targets": targets})[0]
        return [float(out[i, len(p) - 1:len(p) + len(c) - 1].sum()) for i, (p, c) in enumerate(pairs)]

    def prior(self, cands):
        with self.lock:
            found = {c: self.priors[c] for c in cands if c in self.priors}
        missing = [c for c in cands if c not in found]
        if missing:
            found.update(zip(missing, self.logprobs([([BOS], self.encode(c)) for c in missing])))
            with self.lock:
                self.priors.update((c, found[c]) for c in missing)
                while len(self.priors) > 5000:
                    self.priors.popitem(last=False)
        return [found[c] for c in cands]

    def parts(self, context, segments, i):
        """i 番目の文節の (候補, 文脈ありの対数確率, 文頭からの対数確率)。前後の文節は今の1位で埋める。"""
        left = context + "".join(c[0] for _, c in segments[:i])
        right = "".join(c[0] for _, c in segments[i + 1:])
        cands = scored(segments[i][1])
        ctx = [BOS] + self.encode(left)[-MAX_CONTEXT:] if left else [BOS]
        return cands, self.logprobs([(ctx, self.encode(c + right)) for c in cands]), self.prior(cands)

    def scores(self, context, segments, i):
        """i 番目の文節の候補ごとの点数。"""
        cands, cond, prior = self.parts(context, segments, i)
        return {c: a - PRIOR_WEIGHT * b for c, a, b in zip(cands, cond, prior)}


_model = None
_loading = threading.Lock()


def load():
    """モデルを読み込む(数秒かかるので、起動時に別スレッドから呼ぶ)。"""
    global _model
    with _loading:
        if _model is not None:
            return _model
        if not os.path.exists(os.path.join(MODEL_DIR, "model.onnx")):
            log.info("local model not found: %s", MODEL_DIR)
            _model = False
            return _model
        try:
            _model = Model()
        except Exception:
            log.exception("could not load local model")
            _model = False
        return _model


def decide(context, segments):
    """segments: [(読み, [候補...])]。手元で決められた文節は Probs、決められない文節は None。"""
    result = [None] * len(segments)
    if not _model:
        return result  # 無い、または読み込み中
    for i, (_, cands) in enumerate(segments):
        if len(scored(cands)) < 2:
            continue
        s = _model.scores(context, segments, i)
        top, second = sorted(s.values(), reverse=True)[:2]
        if top - second >= MARGIN:
            z = sum(math.exp(v - top) for v in s.values())
            result[i] = Probs({c: math.exp(v - top) / z for c, v in s.items()})
    return result

"""手元の言語モデル exner-rerank-gpt2-small-ja-int8 で候補を採点し、文脈に合う順に並べ替える。
モデルは rinna/japanese-gpt2-small を候補の比較でファインチューニングし(研究用リポジトリの train_lm.py)、
ONNX の int8 にしたもの(tools/export_lm.py で models/lm/ に作る)。rinna 社の公式モデルではない。
無いときや読み込み中は並べ替えない(Mozc の順のまま)。通信はしない。

採点: log P(候補 + 後ろの文節 | 前の文脈) - PRIOR_WEIGHT * log P(候補 | 文頭)。
後ろの項は、文脈に関係なくよく出る語を割り引く。
"""
import logging
import math
import os
import threading
from collections import OrderedDict

from .config import resource_path
from .converter import is_extra

# numpy の OpenBLAS は、CPU のスレッドの数だけ作業用のメモリを確保する(20 スレッドで約 620MB)。
# ここでは行列計算に使わないので1本にする。numpy を読み込む前に決める必要がある
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

log = logging.getLogger(__name__)
MODEL_DIR = resource_path("models", "lm")
# 迷う文節もモデルで並べ替える。ただし Mozc の1位に MOZC_BONUS を足し、僅差では Mozc の1位を残す
# (「あした」を「朝」にするなど、正しい1位を壊すのを防ぐ)。dev の全文節の正解率と、正しい1位を壊した数:
#   Mozc の1位のまま 91.5%。差 6 以上だけ入れ替えて残りを Decisions API に聞く 92.6%。
#   モデルの1位 93.5%(210)。MOZC_BONUS=1 93.6%(107)、2 93.4%(58)、3 93.1%(33)。test でも同じ傾向(2 で 93.4%、59)
# MARGIN は、手元で確実に決められる差(精度 99.5% 以上。test で 74.0% の文節)。覚えた変換を入れ替えるときと、
# tools/eval_local.py で使う。
# ファインチューニング後は、文頭からの確率で割り引かない(重み 0)のがどの精度でもいちばん良かった
MARGIN = 6.0
MOZC_BONUS = 2.0
PRIOR_WEIGHT = 0.0
MAX_CANDS = 8      # 採点する候補の数(Mozc の順で上から)
MAX_CONTEXT = 64   # 前の文脈として使うトークン数
BOS = 1


class Model:
    def __init__(self, model_dir=MODEL_DIR):
        import numpy as np
        import onnxruntime as ort
        import sentencepiece as spm
        self.np = np
        self.sp = spm.SentencePieceProcessor(model_file=os.path.join(model_dir, "spiece.model"))
        ort.disable_telemetry_events()  # 公式の Windows 版は、初めは Windows の利用状況の記録に送る設定になっている
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(4, os.cpu_count() or 1)
        opts.enable_cpu_mem_arena = False  # 使い終わったメモリを取っておかない(常駐時の作業セットが約 140MB 減る)
        self.session = ort.InferenceSession(os.path.join(model_dir, "model.onnx"), opts,
                                            providers=["CPUExecutionProvider"])
        self.priors = OrderedDict()  # 候補 → log P(候補 | 文頭)。文脈によらないので取っておく
        self.lock = threading.Lock()
        # 文脈の KV キャッシュ [層, 2, 1, ヘッド, 長さ, 次元] の、長さ 0 のもの

        past = self.session.get_inputs()[1]
        self.empty = np.zeros([d if isinstance(d, int) else 0 for d in past.shape], dtype=np.float32)

    def encode(self, text):
        return self.sp.encode(text)

    def continuations(self, ctx, conts):
        """同じ文脈 ctx(id 列)に続く conts(id 列のリスト)それぞれの対数確率の和。
        文脈の最後の1語を除いた部分を1回だけ計算して KV キャッシュにし、候補ごとには計算し直さない。"""
        np = self.np
        past = self.empty
        if len(ctx) > 1:
            head = np.array([ctx[:-1]], dtype=np.int64)
            past = self.session.run(["present"], {"input_ids": head, "past": past, "targets": head})[0]
        width = 1 + max(map(len, conts))
        ids = np.zeros((len(conts), width), dtype=np.int64)
        targets = np.zeros_like(ids)
        for i, c in enumerate(conts):
            ids[i, :1 + len(c)] = [ctx[-1]] + c
            targets[i, :len(c)] = c
        out = self.session.run(["logprobs"], {"input_ids": ids, "past": past, "targets": targets})[0]
        return [float(out[i, :len(c)].sum()) for i, c in enumerate(conts)]

    def prior(self, cands):
        with self.lock:
            found = {c: self.priors[c] for c in cands if c in self.priors}
        missing = [c for c in cands if c not in found]
        if missing:
            found.update(zip(missing, self.continuations([BOS], [self.encode(c) for c in missing])))
            with self.lock:
                self.priors.update((c, found[c]) for c in missing)
                while len(self.priors) > 5000:
                    self.priors.popitem(last=False)
        return [found[c] for c in cands]

    def parts(self, context, segments, i, prior=True):
        """i 番目の文節の (候補, 文脈ありの対数確率, 文頭からの対数確率)。前後の文節は今の1位で埋める。
        prior が偽なら、文頭からの対数確率は計算せずに 0 を返す。"""
        left = context + "".join(c[0] for _, c in segments[:i])
        right = "".join(c[0] for _, c in segments[i + 1:])
        cands = segments[i][1][:MAX_CANDS]
        ctx = [BOS] + self.encode(left)[-MAX_CONTEXT:] if left else [BOS]
        cond = self.continuations(ctx, [self.encode(c + right) for c in cands])
        return cands, cond, self.prior(cands) if prior else [0.0] * len(cands)

    def scores(self, context, segments, i):
        """i 番目の文節の候補ごとの点数。"""
        cands, cond, prior = self.parts(context, segments, i, prior=PRIOR_WEIGHT != 0)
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


def loading():
    """読み込みが終わっていないか。"""
    return _model is None


def rerank(context, segments):
    """segments: [(読み, [候補...])]。文節ごとに {候補: 確率} のリストを返す(候補が1つの文節と、
    モデルが無い・読み込み中のときは None)。確率は上から MAX_CANDS 件の候補だけにつく。"""
    result = [None] * len(segments)
    if not _model:
        return result
    for i, (reading, cands) in enumerate(segments):
        if len(cands) < 2:
            continue
        s = _model.scores(context, segments, i)
        for c in cands:  # 記号や日付は確定されないように、順位をつけず後ろに残す
            if is_extra(reading, c):
                s.pop(c, None)
        if not s:
            continue
        if cands[0] in s:  # 先頭が記号(% など)で外したときは足さない
            s[cands[0]] += MOZC_BONUS
        top = max(s.values())
        z = sum(math.exp(v - top) for v in s.values())
        result[i] = {c: math.exp(v - top) / z for c, v in s.items()}
    return result

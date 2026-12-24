"""ローマ字の打ち間違いを直す(試作)。

考え方は noisy channel: 打ったキー列 T に対して、本当に打ちたかったキー列 I の候補を作り、
  点数 = log P(T | I)(打ち間違いの起こりやすさ) + 文としての自然さの差(Exner LM の点数。無ければ Mozc のコスト)
が十分に高いものだけ直す。直さない(打ったとおり)の点数は 0 とみなし、MARGIN を超えたときだけ直す。

打ち間違いの起こりやすさ(事前分布)は、キーボードの配列から一般的な値を入れておく:
  sub  … 隣のキーを打った(shigoto を shigito と打つ: o→i)
  dbl  … 同じキーを 2 回打った(kinou を kinoou と打つ)
  ins  … 隣のキーを余分に打った(arigatou を arigatoiu と打つ)
  del  … キーを 1 つ打ち落とした(watashi を watshi と打つ: a が抜けた)
  swp  … となりあう 2 つのキーの順を入れ替えた(arigatou を arigatuo と打つ)
  swp2 … 母音をはさんだ 2 つの子音を入れ替えた(tokoro を kotoro と打つ)
  cog  … キーは離れているが、音や役割が似ていて打ち違えた(母音どうし a↔e、清音と濁音 t↔d・k↔g など)
自分に合わせる(パーソナライズ): 打ちかけを BackSpace で消して打ち直したとき、消した形と打ち直した形が
上のどれか 1 つ違いなら、その打ち間違いの回数を数える。数えた回数でベイズ更新(ベータ分布の事前分布)するので、
同じ打ち間違いを何度もする人ほど、その打ち間違いを直しやすくなる。消した形と打ち直した形の組そのもの
(shigtoo → shigoto)も覚え、次に同じ形を打ったら強く直す。直した変換を Esc で戻したら、その組は直しにくくする。

覚えたものは PC の中だけ(typo_model.json)に置き、送らない。打った文章そのものは保存しない
(打ち間違いの前後の数文字だけ。ユーザー辞書と同じ扱い)。
"""
import json
import logging
import math
import os
import threading

from .romaji import PREFIXES, Romaji

log = logging.getLogger(__name__)

# キーボードの配列(QWERTY)。行ごとのずれは一般的なキーボードの形
_ROWS = (("qwertyuiop", 0.0), ("asdfghjkl", 0.25), ("zxcvbnm", 0.75))
POS = {c: (i + off, y) for y, (row, off) in enumerate(_ROWS) for i, c in enumerate(row)}
LETTERS = set(POS)


def _near(a, b, reach=1.0):
    (xa, ya), (xb, yb) = POS[a], POS[b]
    return a != b and abs(ya - yb) <= reach and abs(xa - xb) <= reach


NEIGHBORS = {c: sorted(d for d in POS if _near(c, d)) for c in POS}
VOWELS = "aiueo"
# 音や役割が似ていて打ち違えやすい組(打った, 本当)。キーの近さでは説明できないので、座標のモデルとは別に率を持つ
_VOICED = ("td", "kg", "sz", "hb", "hp", "bp", "zj")
COGNATES = ({(a, b) for a in VOWELS for b in VOWELS if a != b}
            | {p for a, b in _VOICED for p in ((a, b), (b, a))})

# ---- 打ち間違いの起こりやすさのモデル(Claude の見積もりの事前分布。値は研究用リポジトリの評価で見直す)
#
# 隣のキー(sub)は、キーの座標から出す: 打ちたいキー j の中心 + その人のずれ μ に、ばらつき σ の 2 次元正規分布で
# 指が落ち、いちばん近いキーが打たれるとみなして P(k を打つ | j) を決める(キーの中心での正規分布の値を、全部のキーで
# 割って近似する)。推定する変数は
#   キーボードの形: 行ごとの横のずれ(一般的な形・ずれが大きい形・小さい形・格子状)
#   打ち方の癖:     ずれ μ(横・縦、キーの幅を 1 とする)、ばらつき σ
# で、格子の上の仮説(4 × 9 × 5 × 8 = 1,440 通り)に重みを付けた事後分布として持つ。直すときは、事後分布で平均した
# 予測分布を使う。そのほかの打ち間違い(重なり・余分・抜け・入れ替え・nn)は、種類ごとの率をベータ分布で持つ。
STAGGERS = ((0.25, 0.75), (0.5, 1.0), (0.0, 0.5), (0.0, 0.0))  # (2 行目, 3 行目) の右へのずれ
STAGGER_PRIOR = (0.7, 0.1, 0.1, 0.1)
MU_X = (-0.4, -0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3, 0.4)
MU_Y = (-0.2, -0.1, 0.0, 0.1, 0.2)
MU_SD = (0.1, 0.07)     # ずれの事前分布(正規分布)の幅。横・縦
SIGMAS = (0.16, 0.18, 0.20, 0.22, 0.24, 0.27, 0.30, 0.34)
SIGMA_PRIOR = (0.08, 0.15, 0.2, 0.2, 0.17, 0.12, 0.06, 0.02)  # 予測分布で、横の隣のキー 1 つあたり約 0.14%、キー 1 回で約 0.3%
DETECT = 0.3            # 隣のキーの打ち間違いのうち、BackSpace の打ち直しとして見える割合の見込み(推測)

RATES = {"dbl": 0.0015, "ins": 0.0006, "del": 0.0015, "swp": 0.0015, "swp2": 0.0005, "cog": 0.0004,
         # nn の打ち落とし: konnichiha は n が 1 つ足りず「こんいちは」になる(nn で ん になるため)。よくあるので高めに
         "nn": 0.02}
PRIOR = dict(RATES, sub=0.0012)  # 互換のため(sub は使わない)
PRIOR_STRENGTH = 300   # 率の事前分布(ベータ分布)の重さ(打つ機会の数に換算)。小さいほど、その人にすぐ合わせる
COG_STRENGTH = 1500    # cog は言い直し(書く → 書き など)とも見分けがつかないので、少しの回数では動かさない
OPPORTUNITY = 1 / 20   # 1 回の打鍵が、ある 1 つの打ち間違い(o の重なり など)の機会になる割合の目安
PAIR_PRIOR = 2.0       # 覚えた組(shigtoo → shigoto)の確率 = 回数 / (回数 + PAIR_PRIOR + 3 × 戻された回数)
PAIR_CONTEXT = 2       # 覚えた組に残す、違うところの前後のキーの数
SUB_MIN = 1e-6         # これより起こりにくい隣のキーの打ち間違いは候補にしない
KEYS = "qwertyuiopasdfghjklzxcvbnm"
KEY_INDEX = {c: i for i, c in enumerate(KEYS)}


def _hypotheses():
    """仮説ごとの log P(k | j)(形 [仮説, j, k])と、事前分布の log の重み、仮説の値。"""
    import numpy as np
    rows = [(i, r) for r, row in enumerate(("qwertyuiop", "asdfghjkl", "zxcvbnm")) for i, _ in enumerate(row)]
    tables, prior, values = [], [], []
    for si, stag in enumerate(STAGGERS):
        off = (0.0,) + stag
        xy = np.array([(i + off[r], r) for i, r in rows], np.float64)
        d = xy[None, :, :] - xy[:, None, :]  # d[j, k] = 中心 k - 中心 j
        for mx in MU_X:
            for my in MU_Y:
                for gi, sg in enumerate(SIGMAS):
                    e = -((d[..., 0] - mx) ** 2 + (d[..., 1] - my) ** 2) / (2 * sg * sg)
                    e -= e.max(axis=1, keepdims=True)
                    lp = e - np.log(np.exp(e).sum(axis=1, keepdims=True))
                    tables.append(lp)
                    prior.append(math.log(STAGGER_PRIOR[si]) + math.log(SIGMA_PRIOR[gi])
                                 - mx * mx / (2 * MU_SD[0] ** 2) - my * my / (2 * MU_SD[1] ** 2))
                    values.append((si, mx, my, sg))
    return np.array(tables), np.array(prior), values


_HYP = None


def hypotheses():
    global _HYP
    if _HYP is None:
        _HYP = _hypotheses()
    return _HYP


# 直すかどうかの判定(研究用リポジトリの評価で決める。値は試作の初期値)
MARGIN = 3.0          # 点数がこれを超えたら直す(Exner LM のとき)
MOZC_SCALE = 700.0    # Mozc のコスト → Exner LM の点数のおおよその換算(コストの差 700 ≈ 点数の差 1)
MOZC_MARGIN = 2.5     # Mozc だけで判定するときの MARGIN(Mozc は文脈を見ないので慎重に)
LETTER_PENALTY = 12.0 # かなにならなかった英字 1 つあたりの不自然さ(Exner LM は英字の辺に点数を付けないので足す)
SCREEN = 2            # Mozc で絞ったあと Exner LM で確かめる候補の数
SCREEN_GATE = -3.0    # Mozc での点数がこれ以下の候補は Exner LM で確かめない(時間の節約)
MAX_RAW = 48          # これより長いキー列は見ない(時間がかかるので)


def kana_of(raw):
    r = Romaji()
    for ch in raw:
        r.feed(ch)
    return r.flush()


def letters_in(kana):
    """かなにならずに残った英字(全角の小文字)の数。"""
    return sum(1 for c in kana if "ａ" <= c <= "ｚ")


def has_letter_run(kana):
    """かなにならない英字が、打ちかけのローマ字(ｓｈ・ｃｈ・ｋｙ など)でない形で 2 つ以上続く(ｐｄｆ など)。
    英単語かもしれないので、ここでは直さない(日本語モードのまま英単語を打つ機能とぶつかるところ。
    docs/ideas の typo-correction を参照)。"""
    runs, run = [], ""
    for c in kana + " ":
        if "ａ" <= c <= "ｚ":
            run += chr(ord(c) - 0xFEE0)
        else:
            if run:
                runs.append(run)
            run = ""
    return any(len(r) >= 2 and r not in PREFIXES for r in runs)


def _swappable(t):
    """子音・母音・子音の 3 つ(kot と tok のように、子音だけを入れ替えうる)。"""
    return (len(t) == 3 and t[1] in VOWELS and t[0] != t[2]
            and all(c in LETTERS and c not in VOWELS for c in (t[0], t[2])))


def diff_one(typed, intended):
    """typed が intended から打ち間違い 1 つでできるなら (種類のキー, 位置) を、でなければ None。"""
    lt, li = len(typed), len(intended)
    if typed == intended:
        return None
    p = 0
    while p < min(lt, li) and typed[p] == intended[p]:
        p += 1
    if lt == li:
        if typed[p + 1:] == intended[p + 1:]:
            a, b = typed[p], intended[p]
            if (a, b) in COGNATES and not _near(a, b):  # 座標のモデル(ばらつき σ)には数えない
                return f"cog:{a}>{b}", p
            if a in LETTERS and b in LETTERS and _near(a, b, 2.0):  # 2 キーより離れたものは別の語に打ち直したとみる
                return f"sub:{a}>{b}", p
            return None
        if p + 1 < lt and typed[p] == intended[p + 1] and typed[p + 1] == intended[p] and typed[p + 2:] == intended[p + 2:]:
            return f"swp:{typed[p]}{typed[p + 1]}", p
        if typed[p:p + 3] == intended[p:p + 3][::-1] and typed[p + 3:] == intended[p + 3:] and _swappable(typed[p:p + 3]):
            return f"swp2:{typed[p]}{typed[p + 2]}", p
        return None
    if lt == li + 1:  # 余分に 1 つ打った
        for q in range(p, lt):
            if typed[:q] + typed[q + 1:] == intended:
                x = typed[q]
                around = typed[q - 1:q] + typed[q + 1:q + 2]
                if x in around:
                    return f"dbl:{x}", q
                if x in LETTERS and any(c in LETTERS and _near(x, c) for c in around):
                    return f"ins:{x}", q
        return None
    if lt + 1 == li:  # 1 つ打ち落とした
        for q in range(p, li):
            if intended[:q] + intended[q + 1:] == typed:
                return f"del:{intended[q]}", q
        return None
    return None


class TypoModel:
    """打ち間違いの確率(キーボードの形と打ち方の癖の事後分布 + 種類ごとの率)。path に十分統計量(回数)を保存する。"""

    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.keys = 0       # 数えた打鍵の数(率の分母に使う)
        self.letters = {}   # 打った英字 → 回数(打ち間違いが見えなかった打鍵として、事後分布の更新に使う)
        self.ops = {}       # 種類のキー(sub:i>o、dbl:o など) → 回数
        self.pairs = {}     # "打った形\t直した形" → [回数, 戻された回数]
        self.dirty = False
        self._post = None   # (重み, 予測分布 P[j, k]) のキャッシュ。回数が変わったら作り直す
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                self.keys = int(data.get("keys", 0))
                self.letters = {k: int(v) for k, v in data.get("letters", {}).items() if k in KEY_INDEX}
                self.ops = {k: int(v) for k, v in data.get("ops", {}).items()}
                self.pairs = {k: [int(v[0]), int(v[1])] for k, v in data.get("pairs", {}).items()}
            except (OSError, ValueError, TypeError, IndexError, AttributeError):
                pass

    # ---- 事後分布
    def posterior(self):
        """(仮説ごとの重み, 予測分布 P[j, k] = 打ちたいキー j のとき k を打つ確率)。"""
        post = self._post
        if post is not None:
            return post
        import numpy as np
        table, prior, _ = hypotheses()
        logw = prior.copy()
        p_hit = np.exp(table[:, np.arange(len(KEYS)), np.arange(len(KEYS))])  # [仮説, j] 正しく打つ確率
        # 打ち間違いが見えなかった打鍵: 1 - DETECT × P(打ち間違い)
        for c, n in self.letters.items():
            j = KEY_INDEX[c]
            logw += n * np.log1p(-DETECT * (1 - p_hit[:, j]))
        # 見えた打ち間違い(BackSpace の打ち直し): 打った k は「見えなかった打鍵」として数えたので、その分を戻す
        for op, n in self.ops.items():
            if op.startswith("sub:"):
                a, b = op[4:].split(">")
                if a in KEY_INDEX and b in KEY_INDEX:
                    j, k = KEY_INDEX[b], KEY_INDEX[a]
                    logw += n * (table[:, j, k] - np.log1p(-DETECT * (1 - p_hit[:, k])))
        w = np.exp(logw - logw.max())
        w /= w.sum()
        pred = np.einsum("h,hjk->jk", w, np.exp(table))
        self._post = (w, pred)
        return self._post

    def describe(self):
        """事後分布の要約(確かめ用): 形ごとの確率、ずれ μ とばらつき σ の平均。"""
        w, _ = self.posterior()
        _, _, values = hypotheses()
        shape = [0.0] * len(STAGGERS)
        mx = my = sg = 0.0
        for wi, (si, x, y, g) in zip(w, values):
            shape[si] += wi
            mx, my, sg = mx + wi * x, my + wi * y, sg + wi * g
        return {"shape": [round(float(v), 3) for v in shape], "mu": (round(float(mx), 3), round(float(my), 3)),
                "sigma": round(float(sg), 3)}

    # ---- 確率
    def sub_logp(self, typed, intended):
        """打ちたいキー intended のとき、typed を打つ確率の log(予測分布)。"""
        _, pred = self.posterior()
        return math.log(max(float(pred[KEY_INDEX[intended], KEY_INDEX[typed]]), 1e-12))

    def logp(self, op):
        kind, arg = op.split(":", 1)
        if kind == "sub":
            a, b = arg.split(">")
            return self.sub_logp(a, b)
        p0 = RATES[kind]
        m = self.keys * OPPORTUNITY
        strength = COG_STRENGTH if kind == "cog" else PRIOR_STRENGTH
        return math.log((self.ops.get(op, 0) + strength * p0) / (m + strength))

    def pair_logp(self, wrong, right):
        c, rej = self.pairs.get(f"{wrong}\t{right}", (0, 0))
        if c <= 0:
            return None
        return math.log(c / (c + PAIR_PRIOR + 3 * rej))

    # ---- 候補
    def candidates(self, raw):
        """打ったキー列 raw から、本当に打ちたかったキー列の候補 {キー列: (log 確率, 種類のキー)}。"""
        _, pred = self.posterior()
        out = {}

        def add(cand, lp, op):
            if cand != raw and (cand not in out or lp > out[cand][0]):
                out[cand] = (lp, op)

        n = len(raw)
        for i, a in enumerate(raw):
            if a not in LETTERS:
                continue
            ka = KEY_INDEX[a]
            for b in KEYS:  # 本当は b を打ちたかった(キーの座標と癖から、起こりうるものだけ)
                p = float(pred[KEY_INDEX[b], ka])
                if b != a and p >= SUB_MIN:
                    add(raw[:i] + b + raw[i + 1:], math.log(p), f"sub:{a}>{b}")
                if (a, b) in COGNATES:
                    op = f"cog:{a}>{b}"
                    add(raw[:i] + b + raw[i + 1:], self.logp(op), op)
            around = raw[i - 1:i] + raw[i + 1:i + 2]
            if a in around:  # 同じキーを 2 回打った
                add(raw[:i] + raw[i + 1:], self.logp(f"dbl:{a}"), f"dbl:{a}")
            else:  # 隣のキーを余分に打った: 率 × 前後のキーからその位置に指が落ちる確率
                near = [float(pred[KEY_INDEX[c], ka]) / max(1e-9, 1 - float(pred[KEY_INDEX[c], KEY_INDEX[c]]))
                        for c in around if c in KEY_INDEX]
                if near and max(near) >= 0.01:
                    add(raw[:i] + raw[i + 1:], self.logp(f"ins:{a}") + math.log(max(near)), f"ins:{a}")
            if i + 1 < n and raw[i + 1] in LETTERS and raw[i + 1] != a:  # 順を入れ替えた
                op = f"swp:{a}{raw[i + 1]}"
                add(raw[:i] + raw[i + 1] + a + raw[i + 2:], self.logp(op), op)
            if _swappable(raw[i:i + 3]):  # 子音だけを入れ替えた
                op = f"swp2:{a}{raw[i + 2]}"
                add(raw[:i] + raw[i:i + 3][::-1] + raw[i + 3:], self.logp(op), op)
        # 1 つ打ち落とした: 母音・n・y・h と、前後のキーの重ね(っ)。末尾に足すのは「打ちかけ」と区別できないのでしない
        for i in range(1, n):
            prev, nxt = raw[i - 1], raw[i]
            if prev not in LETTERS and nxt not in LETTERS:
                continue
            for y in set(VOWELS + "nyh" + prev + nxt) & LETTERS:
                if y == "i" and raw[max(0, i - 2):i] in ("te", "de"):
                    continue  # 思ってました・してる の い抜きは話し言葉の書き方なので、い を足さない
                kind = "nn" if y == "n" and raw[i - 2:i] == "nn" and nxt in VOWELS + "y" else "del"
                op = f"{kind}:{y}"
                add(raw[:i] + y + raw[i:], self.logp(op), op)
        # 覚えた組(その人がよくする打ち間違い)
        for key in self.pairs:
            wrong, right = key.split("\t")
            at = raw.find(wrong)
            while at >= 0:
                lp = self.pair_logp(wrong, right)
                if lp is not None:
                    add(raw[:at] + right + raw[at + len(wrong):], lp, "pair:" + key)
                at = raw.find(wrong, at + 1)
        return out

    # ---- 学習
    def count_keys(self, n=1, ch=None):
        """打鍵を数える。ch(打った英字)を渡すと、打ち間違いが見えなかった打鍵として事後分布の更新に使う。"""
        with self.lock:
            self.keys += n
            if ch in KEY_INDEX:
                self.letters[ch] = self.letters.get(ch, 0) + n
                self._post = None
            self.dirty = True

    def learn(self, typed, intended):
        """BackSpace で typed を消して intended と打ち直した。1 つ違いなら数えて True。"""
        found = diff_one(typed, intended)
        if not found:
            return False
        op, at = found
        lo = max(0, at - PAIR_CONTEXT)
        wrong = typed[lo:at + PAIR_CONTEXT + 2]
        right = intended[lo:at + PAIR_CONTEXT + 2 + len(intended) - len(typed)]
        with self.lock:
            self.ops[op] = self.ops.get(op, 0) + 1
            if len(wrong) >= 3 and wrong != right:
                c = self.pairs.setdefault(f"{wrong}\t{right}", [0, 0])
                c[0] += 1
            self._post = None
            self.dirty = True
        log.info("typo learned: %s", op)
        return True

    def reject(self, pair_key=None, op=None):
        """直した変換を戻された: その組を直しにくくする。"""
        with self.lock:
            if pair_key and pair_key in self.pairs:
                self.pairs[pair_key][1] += 1
            elif op and op.startswith("pair:"):
                k = op[5:]
                if k in self.pairs:
                    self.pairs[k][1] += 1
            self.dirty = True

    def save(self):
        if not self.path:
            return
        with self.lock:
            if not self.dirty:
                return
            data = {"keys": self.keys, "letters": dict(self.letters), "ops": dict(self.ops),
                    "pairs": {k: list(v) for k, v in self.pairs.items()}}
            self.dirty = False
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            log.exception("could not save typo model")


class Corrector:
    """読みを直すかを決める。mozc_cost(読み) → Mozc のコスト、lm_total(文脈, 読み) → Exner LM の 1 位の点数。"""

    def __init__(self, model, mozc_cost, lm_total=None):
        self.model, self.mozc_cost, self.lm_total = model, mozc_cost, lm_total

    def correct(self, raw, kana, context="", use_lm=True):
        """直すなら {"to": 直した読み, "raw": キー列, "op": 種類, "score": 点数}、直さないなら None。"""
        if not raw or len(raw) > MAX_RAW or len(kana) < 2 or not any(c in LETTERS for c in raw):
            return None
        if kana_of(raw) != kana or has_letter_run(kana):
            return None
        base_letters = letters_in(kana)
        base = self.mozc_cost(kana) + LETTER_PENALTY * MOZC_SCALE * base_letters
        screened = {}
        for cand, (lp, op) in self.model.candidates(raw).items():
            k2 = kana_of(cand)
            if k2 == kana or letters_in(k2) > base_letters or has_letter_run(k2):
                continue
            gain = (base - self.mozc_cost(k2) - LETTER_PENALTY * MOZC_SCALE * letters_in(k2)) / MOZC_SCALE
            score = gain + lp
            if k2 not in screened or score > screened[k2][0]:
                screened[k2] = (score, lp, op, cand)
        if not screened:
            return None
        top = sorted(screened.items(), key=lambda kv: -kv[1][0])[:SCREEN]
        if use_lm and self.lm_total is not None:
            s0 = self.lm_total(context, kana) - LETTER_PENALTY * base_letters
            best = None
            for k2, (ms, lp, op, cand) in top:
                if ms < SCREEN_GATE:  # Mozc でも見込みのないもの
                    continue
                s = self.lm_total(context, k2) - s0 + lp
                # 直すかは Exner LM の点数で決め、直し方が 2 つ以上あれば Mozc の点数も足して選ぶ
                # (Exner LM の合計点は読みの長さで偏るので、しごと と しごとお のような違いは Mozc に助けてもらう)
                if s > MARGIN and (best is None or s + ms > best["rank"]):
                    best = {"to": k2, "raw": cand, "op": op, "score": round(s, 2), "rank": s + ms}
            if best:
                del best["rank"]
            return best
        k2, (ms, lp, op, cand) = top[0]
        if ms > MOZC_MARGIN:
            return {"to": k2, "raw": cand, "op": op, "score": round(ms, 2)}
        return None

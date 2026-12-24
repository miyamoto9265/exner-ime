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


def _near(a, b):
    (xa, ya), (xb, yb) = POS[a], POS[b]
    return a != b and abs(ya - yb) <= 1 and abs(xa - xb) <= 1.0


NEIGHBORS = {c: sorted(d for d in POS if _near(c, d)) for c in POS}
VOWELS = "aiueo"

# 打ち間違いの事前確率(打ちたいキー 1 回あたり)。一般的な打ち間違いの率(打鍵の 1〜3%、
# 内訳は 隣のキー 4 割・抜け 2〜3 割・余分 2 割・入れ替え 1〜2 割)を目安に、キー 1 つあたりに割った値(Claude の見積もり)
PRIOR = {"sub": 0.0012, "dbl": 0.0015, "ins": 0.0006, "del": 0.0015, "swp": 0.0015,
         # nn の打ち落とし: konnichiha は n が 1 つ足りず「こんいちは」になる(nn で ん になるため)。よくあるので高めに
         "nn": 0.02}
PRIOR_STRENGTH = 300   # 事前分布の重さ(打つ機会の数に換算)。小さいほど、その人の打ち間違いにすぐ合わせる
OPPORTUNITY = 1 / 20   # 1 回の打鍵が、ある 1 つの打ち間違い(o→i など)の機会になる割合の目安
PAIR_PRIOR = 2.0       # 覚えた組(shigtoo → shigoto)の確率 = 回数 / (回数 + PAIR_PRIOR + 3 × 戻された回数)
PAIR_CONTEXT = 2       # 覚えた組に残す、違うところの前後のキーの数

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
            if a in LETTERS and b in LETTERS and _near(a, b):
                return f"sub:{a}>{b}", p
            return None
        if p + 1 < lt and typed[p] == intended[p + 1] and typed[p + 1] == intended[p] and typed[p + 2:] == intended[p + 2:]:
            return f"swp:{typed[p]}{typed[p + 1]}", p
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
    """打ち間違いの確率(事前分布 + その人の回数)。path に回数を保存する。"""

    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.keys = 0     # 数えた打鍵の数(確率の分母に使う)
        self.ops = {}     # 種類のキー → 回数
        self.pairs = {}   # "打った形\t直した形" → [回数, 戻された回数]
        self.dirty = False
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                self.keys = int(data.get("keys", 0))
                self.ops = {k: int(v) for k, v in data.get("ops", {}).items()}
                self.pairs = {k: [int(v[0]), int(v[1])] for k, v in data.get("pairs", {}).items()}
            except (OSError, ValueError, TypeError, IndexError, AttributeError):
                pass

    # ---- 確率
    def logp(self, op):
        kind = op.split(":", 1)[0]
        p0 = PRIOR[kind]
        m = self.keys * OPPORTUNITY
        return math.log((self.ops.get(op, 0) + PRIOR_STRENGTH * p0) / (m + PRIOR_STRENGTH))

    def pair_logp(self, wrong, right):
        c, rej = self.pairs.get(f"{wrong}\t{right}", (0, 0))
        if c <= 0:
            return None
        return math.log(c / (c + PAIR_PRIOR + 3 * rej))

    # ---- 候補
    def candidates(self, raw):
        """打ったキー列 raw から、本当に打ちたかったキー列の候補 {キー列: (log 確率, 種類のキー)}。"""
        out = {}

        def add(cand, op):
            lp = self.logp(op)
            if cand != raw and (cand not in out or lp > out[cand][0]):
                out[cand] = (lp, op)

        n = len(raw)
        for i, a in enumerate(raw):
            if a not in LETTERS:
                continue
            for b in NEIGHBORS[a]:  # 隣のキーを打った: 本当は b
                add(raw[:i] + b + raw[i + 1:], f"sub:{a}>{b}")
            around = raw[i - 1:i] + raw[i + 1:i + 2]
            if a in around:  # 同じキーを 2 回打った
                add(raw[:i] + raw[i + 1:], f"dbl:{a}")
            elif any(c in LETTERS and _near(a, c) for c in around):  # 隣のキーを余分に打った
                add(raw[:i] + raw[i + 1:], f"ins:{a}")
            if i + 1 < n and raw[i + 1] in LETTERS and raw[i + 1] != a:  # 順を入れ替えた
                add(raw[:i] + raw[i + 1] + a + raw[i + 2:], f"swp:{a}{raw[i + 1]}")
        # 1 つ打ち落とした: 母音・n・y・h と、前後のキーの重ね(っ)。末尾に足すのは「打ちかけ」と区別できないのでしない
        for i in range(1, n):
            prev, nxt = raw[i - 1], raw[i]
            if prev not in LETTERS and nxt not in LETTERS:
                continue
            for y in set(VOWELS + "nyh" + prev + nxt) & LETTERS:
                if y == "i" and raw[max(0, i - 2):i] in ("te", "de"):
                    continue  # 思ってました・してる の い抜きは話し言葉の書き方なので、い を足さない
                kind = "nn" if y == "n" and raw[i - 2:i] == "nn" and nxt in VOWELS + "y" else "del"
                add(raw[:i] + y + raw[i:], f"{kind}:{y}")
        # 覚えた組(その人がよくする打ち間違い)
        for key in self.pairs:
            wrong, right = key.split("\t")
            at = raw.find(wrong)
            while at >= 0:
                lp = self.pair_logp(wrong, right)
                cand = raw[:at] + right + raw[at + len(wrong):]
                if lp is not None and cand != raw and (cand not in out or lp > out[cand][0]):
                    out[cand] = (lp, "pair:" + key)
                at = raw.find(wrong, at + 1)
        return out

    # ---- 学習
    def count_keys(self, n=1):
        with self.lock:
            self.keys += n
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
            data = {"keys": self.keys, "ops": dict(self.ops), "pairs": {k: list(v) for k, v in self.pairs.items()}}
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

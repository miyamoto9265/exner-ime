"""語の読みの候補を、MeCab(UniDic)の読みと Mozc 辞書の読みから集める(Dejerine v3 の読み付け)。

UniDic は語ごとに読みを 1 つしか返さない(描き → えがき、私 → わたくし)。実際の入力では「かき」「わたし」とも
打つので、Mozc 辞書にある同じ表記の別の読みも候補にし、Mozc のコストから確率を付ける。
Mozc のコストはおおよそ -500 × log(確率) なので、同じ表記の読みどうしは exp(-コスト / 500) の比で選ぶ。

別の読みを足すのは、語として読みが決まりやすいものだけにする:
  - 2 文字以上の表記(日本 → にほん/にっぽん、一昨日 → おととい/いっさくじつ)
  - 活用する語は辞書形(描く → えがく/かく)の読みを引き、語幹を付け替える(描き → えがき/かき)
1 文字の漢字の語(方・人・日 など)は Mozc の読みが文脈によって大きく違い、多くは誤りになるので足さない。

使い方(ほかのスクリプトから):
    r = Readings(mozc_dir)          # Mozc 辞書の dictionary*.txt があるディレクトリ
    toks = r.tokens(sentence)       # [(表記, MeCab の読み, {読み: 確率})]。読めない語があれば None
"""
import glob
import math
import os
import re
import sys

import MeCab
import unidic_lite

KANA_FIELD = 17   # 書字形の仮名(make_homophone_data.py と同じ)
LEMMA_FIELD = 7
LEMMA_KANA_FIELD = 18
KANA = re.compile(r"^[ぁ-ゖァ-ヺー]+$")
KANJI = re.compile(r"[一-龯々〆ヶ]")
SYMBOLS = set("、。！？「」『』（）・ー〜…―：")
COST_SCALE = 500.0   # Mozc のコストを確率に直す尺度
MAX_COST_GAP = 1200  # いちばん安い読みよりこれ以上高い読みは捨てる(確率で 9% 未満)。
# Mozc は よくある誤読(げいいん・ふいんき)を正しい読みより約 1500 高いコストで入れているので、それも落ちる
# 読みの候補に使わない品詞(id.def の品詞名に含まれる語)。人名・地名の読み(一人 → かずと)、
# 接尾語の連濁形(会社 → がいしゃ)、数詞の読み(一人 → いちにん)を除く
SKIP_POS = ("固有名詞", "接尾", "人名", "名詞,数")
VOICED = str.maketrans("かきくけこさしすせそたちつてとはひふへほ", "がぎぐげござじずぜぞだぢづでどばびぶべぼ")
# UniDic の読みが入力の慣習と合わないもの。値は {読み: 重み}(MeCab の読みより優先する)
OVERRIDE = {"私": {"わたし": 0.8, "わたくし": 0.2}}


def to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


ZU = str.maketrans("づぢ", "ずじ")


def rendaku(r, kana):
    """r が kana の頭を濁らせただけの形(複合語の中でだけ使う読み: かいしゃ → がいしゃ、つくり → ずくり)か、
    「ず/づ」「じ/ぢ」の打ち間違いの形(つづける → つずける)"""
    if r == kana or len(r) != len(kana):
        return False
    if r.translate(ZU) == kana.translate(ZU):
        return True
    return r[1:] == kana[1:] and r[0].translate(ZU) == kana[0].translate(VOICED).translate(ZU)


def load_mozc(mozc_dir):
    """表記 → {読み: いちばん安いコスト}"""
    idx = {}
    paths = sorted(glob.glob(os.path.join(mozc_dir, "dictionary*.txt")))
    if not paths:
        raise FileNotFoundError(f"Mozc の辞書が無い: {mozc_dir}")
    skip = set()
    id_def = os.path.join(mozc_dir, "id.def")
    if os.path.exists(id_def):
        with open(id_def, encoding="utf-8") as f:
            for line in f:
                num, _, pos = line.rstrip("\n").partition(" ")
                if any(x in pos for x in SKIP_POS):
                    skip.add(num)
    else:
        print("id.def が無いので品詞で絞らない:", id_def, file=sys.stderr)
    for path in paths:
        with open(path, encoding="utf-8") as f:
            for line in f:
                cols = line.rstrip("\n").split("\t")
                if len(cols) < 5 or not KANA.match(cols[0]) or cols[1] in skip:
                    continue
                surface, reading, cost = cols[4], to_hiragana(cols[0]), int(cols[3])
                d = idx.setdefault(surface, {})
                if reading not in d or cost < d[reading]:
                    d[reading] = cost
    return idx


def distribution(costs):
    """{読み: コスト} → {読み: 確率}"""
    lo = min(costs.values())
    w = {r: math.exp(-(c - lo) / COST_SCALE) for r, c in costs.items() if c - lo <= MAX_COST_GAP}
    z = sum(w.values())
    return {r: v / z for r, v in w.items()}


class Readings:
    def __init__(self, mozc_dir, tagger=None):
        self.mozc = load_mozc(mozc_dir)
        self.tagger = tagger or MeCab.Tagger(
            "-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r " + os.devnull)

    def alternatives(self, surface, f, kana):
        """Mozc 辞書から引いた {読み: 確率}。足さない語は {}"""
        if not KANJI.search(surface):
            return {}
        conj = len(f) > 4 and f[4] not in ("", "*")
        if not conj:
            return distribution(self.mozc[surface]) if len(surface) >= 2 and surface in self.mozc else {}
        # 活用する語: 辞書形の読みを引き、MeCab の読みと辞書形の読みで共通する語幹の先を付け替える。
        # 活用形の表記をそのまま引くと別の語の読みが混ざる(行っ → おこなっ)ので引かない
        lemma = f[LEMMA_FIELD] if len(f) > LEMMA_FIELD else ""
        lbase = to_hiragana(f[LEMMA_KANA_FIELD]) if len(f) > LEMMA_KANA_FIELD and f[LEMMA_KANA_FIELD] not in ("", "*") else ""
        if len(lemma) < 2 or not lbase or lemma not in self.mozc:
            return {}
        cp = 0
        while cp < min(len(kana), len(lbase)) and kana[cp] == lbase[cp]:
            cp += 1
        cut = len(lbase) - cp
        out = {}
        for r, p in distribution(self.mozc[lemma]).items():
            if cut <= len(r) and r[len(r) - cut:] == lbase[cp:]:
                out[r[:len(r) - cut] + kana[cp:]] = out.get(r[:len(r) - cut] + kana[cp:], 0) + p
        # 活用形の表記が辞書にあれば、その表記の読みにある形だけ残す(行く → ゆっ は 行っ の読みに無いので落とす)
        if surface in self.mozc:
            out = {r: p for r, p in out.items() if r in self.mozc[surface] or r == kana}
        if kana not in out or len(out) < 2:
            return {}  # 辞書形の読みが MeCab と合わない(別の語)か、別の読みが無い
        z = sum(out.values())
        return {r: p / z for r, p in out.items()}  # 辞書形の読みが MeCab と合わない(別の語)ときは足さない

    def tokens(self, sentence):
        """[(表記, MeCab の読み, {読み: Mozc での確率})]。読めない語があれば None"""
        out = []
        node = self.tagger.parseToNode(sentence)
        while node:
            s = node.surface
            if s:
                f = node.feature.split(",")
                if all(c in SYMBOLS for c in s):
                    out.append((s, s, {}))
                elif KANA.match(s):
                    out.append((s, to_hiragana(s), {}))  # かなは書いたまま(「は」「へ」も入力どおり)
                elif len(f) > KANA_FIELD and f[KANA_FIELD] not in ("", "*"):
                    kana = to_hiragana(f[KANA_FIELD])
                    alt = self.alternatives(s, f, kana)
                    if alt:
                        alt = {r: p for r, p in alt.items() if not rendaku(r, kana)}
                        alt = {} if len(alt) < 2 else {r: p / sum(alt.values()) for r, p in alt.items()}
                    out.append((s, kana, alt))
                else:
                    return None
            node = node.next
        return out


def mix(surface, mecab, alt, p_alt):
    """読みの {読み: 確率}。OVERRIDE の語はその表のまま。ほかは MeCab の読みに 1 - p_alt、Mozc の分布に p_alt"""
    if surface in OVERRIDE:
        return dict(OVERRIDE[surface])
    if not alt:
        return {mecab: 1.0}
    out = {mecab: 1.0 - p_alt}
    for r, p in alt.items():
        out[r] = out.get(r, 0.0) + p_alt * p
    return out


def sample(dist, rng):
    x, acc = rng.random(), 0.0
    for r, p in dist.items():
        acc += p
        if x < acc:
            return r
    return r


# 補助動詞(「て」「で」の後)はかな書きにする(MCK-Bench の表記の規則と同じ。公用文の書き方もこれ)
AUX_LEMMAS = {"見る", "来る", "行く", "置く", "居る", "頂く", "下さる", "貰う", "上げる", "呉れる", "欲しい",
              "仕舞う", "遣る", "差し上げる", "致す"}
ALWAYS_KANA = {"出来る"}  # 動詞の「できる」(出来事・出来上がる は別の語なので変えない)


def kana_aux(tagger, text):
    """補助動詞と「出来る」をかな書きにした文。(文, 書き換えた数)"""
    out, n, prev = [], 0, None
    node = tagger.parseToNode(text)
    while node:
        s = node.surface
        if s:
            f = node.feature.split(",")
            lemma = f[LEMMA_FIELD] if len(f) > LEMMA_FIELD else ""
            kana = to_hiragana(f[KANA_FIELD]) if len(f) > KANA_FIELD and f[KANA_FIELD] not in ("", "*") else ""
            after_te = prev is not None and prev[0] in ("て", "で") and prev[1] == "接続助詞"
            after_noun = prev is not None and prev[2] in ("名詞", "接頭辞")
            if kana and KANJI.search(s) and f[0] in ("動詞", "形容詞") and (
                    (lemma in AUX_LEMMAS and after_te) or (lemma == "下さる" and after_noun) or lemma in ALWAYS_KANA):
                out.append(kana)
                n += 1
            else:
                out.append(s)
            prev = (s, f[1] if len(f) > 1 else "", f[0])
        node = node.next
    return "".join(out), n

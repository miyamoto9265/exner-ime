"""端末内のかな漢字変換 (Mozc の辞書を MeCab で引く。mozcpy 同梱の辞書を使う)。"""
import ctypes
import importlib.util
import os
import shutil
import sys
import tempfile
import threading

import MeCab

from . import dictfix
from .config import LOCAL
from .romaji import is_alnum_run, to_katakana
# 辞書の外から足す候補(記号・絵文字・単漢字・数字・日付)は symbols.py。変換の候補とは別に、engine が差し込む
from .symbols import is_extra  # noqa: F401  (exner_lm・local_lm が使う)

# 前の文節にくっつく語(助詞・助動詞・活用語尾など)。文節の区切りを決めるのに使う
FUNCTION_WORDS = {
    "が", "を", "に", "へ", "と", "で", "や", "の", "は", "も", "から", "まで", "より", "ね", "よ", "か", "な",
    "ぞ", "さ", "わ", "て", "た", "だ", "だっ", "ない", "ます", "です", "まし", "でし", "ませ", "ん", "う", "よう",
    "しよ", "しよう", "しましょ", "しましょう", "ましょ", "ましょう", "ちゃっ", "じゃっ",
    "れる", "られる", "せる", "させる", "たい", "ば", "ながら", "けど", "けれど", "し", "ので", "のに", "って",
    "ちゃう", "じゃ", "かな", "かも", "でしょ", "でしょう", "だろ", "だろう", "ら", "り", "る", "れ", "ろ",
    "ず", "ぬ", "なかっ", "なく", "なけれ", "たら", "たり", "てる", "ている", "とか", "など", "なら",
    "ほど", "くらい", "ぐらい", "だけ", "しか", "こそ", "でも", "では", "には", "とは", "へは",
    "、", "。", "！", "？", "ー", "っ", "い", "く", "け", "さん", "ちゃん", "くん", "さま", "たち",
}
_PUNCT = "、。！？ー・「」（）"
_SAME_WORD_CACHE = {}


def is_kana(s):
    return bool(s) and all("ぁ" <= c <= "ゖ" or c in _PUNCT for c in s)


def _has_kanji(s):
    return any("\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf" or c == "々" for c in s)


def same_word(reading, a, b, slack=3500):
    """読み reading に対する 2 つの候補 a, b が同じ品詞構成の表記違い(おいしい/美味しい、きれい/綺麗、わりと/割りと 等)か。
    別品詞の同音語(どう/同、しよう/使用・仕様、こと/事 等)なら False。"""
    key = (reading, a, b)
    cached = _SAME_WORD_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_SAME_WORD_CACHE) > 4096:
        _SAME_WORD_CACHE.clear()
    t = tagger()
    lat = MeCab.Lattice()
    lat.set_sentence(reading)
    lat.set_request_type(MeCab.MECAB_ALL_MORPHS)
    t.parse(lat)
    b2c, nb = {}, 0
    for i, ch in enumerate(reading):
        b2c[nb] = i
        nb += len(ch.encode("utf-8"))
    b2c[nb] = len(reading)
    by_s = {}
    for pos in range(nb):
        s = b2c.get(pos)
        if s is None:
            continue
        n = lat.begin_nodes(pos)
        while n:
            e = b2c.get(pos + n.length)
            w = n.feature if n.stat == MeCab.MECAB_NOR_NODE else n.surface
            if e is not None and e > s and w:
                attr = (n.lcAttr, n.rcAttr)
                if w in a or w in b:
                    by_s.setdefault(s, []).append((e, w, attr, n.wcost))
                # 送りがな付きの漢字語(割り・可愛い 等)は、対応するひらがな表記も同じ品詞の語として扱う
                if _has_kanji(w) and any("ぁ" <= c <= "ゖ" for c in w):
                    kana_span = reading[s:e]
                    if kana_span in a or kana_span in b:
                        by_s.setdefault(s, []).append((e, kana_span, attr, n.wcost))
            n = n.bnext

    def sigs(target):
        dp = {(0, 0): [(0, 0, ())]}
        for i in range(len(reading)):
            for (ci, cj), states in list(dp.items()):
                if ci != i:
                    continue
                states.sort(key=lambda x: (x[0], x[1]))
                h0, c0, _ = states[0]
                kept = [st for st in states if st[0] == h0 and st[1] <= c0 + slack][:8]
                for e, w, attr, wc in by_s.get(i, ()):
                    if target.startswith(w, cj):
                        nxt = dp.setdefault((e, cj + len(w)), [])
                        for h, c, sg in kept:
                            nxt.append((h + 1, c + wc, sg + (attr,)))
        finals = dp.get((len(reading), len(target)), [])
        if not finals:
            return set()
        finals.sort(key=lambda x: (x[0], x[1]))
        h0, c0, _ = finals[0]
        return {sg for h, c, sg in finals if h == h0 and c <= c0 + slack}

    res = bool(sigs(a) & sigs(b))
    _SAME_WORD_CACHE[key] = res
    return res


def _dict_dir():
    base = getattr(sys, "_MEIPASS", None)
    if base:
        path = os.path.join(base, "mozcpy", "dic")
    else:
        spec = importlib.util.find_spec("mozcpy")
        path = os.path.join(list(spec.submodule_search_locations)[0], "dic")
    return _without_spaces(path)


def _without_spaces(path):
    """MeCab は引数を空白で区切るので、"Program Files" のような空白入りの場所を渡せない。
    短い名前 (PROGRA~1) に変え、それもできなければ空白のない場所に辞書を写す。"""
    if " " not in path:
        return path
    if sys.platform == "win32":
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024) and " " not in buf.value:
            return buf.value
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    candidates = [os.path.join(LOCAL, "dic"), os.path.join(tempfile.gettempdir(), f"exner-ime-dic-{uid}"), "/tmp/exner-ime-dic"]
    for copy in candidates:
        if " " not in copy:
            marker = os.path.join(copy, "tag-version.txt")
            src_marker = os.path.join(path, "tag-version.txt")
            if not (os.path.exists(marker) and open(marker).read() == open(src_marker).read()):
                shutil.copytree(path, copy, dirs_exist_ok=True)
            return copy
    raise RuntimeError(f"辞書の場所に空白が含まれています: {path}")


_model = None
_model_lock = threading.Lock()


def tagger():
    """Mozc の辞書の MeCab.Tagger。辞書は 1 つの MeCab.Model を共有する(Tagger ごとに辞書を開くと、
    同じ辞書のファイルが何度もメモリに割り当てられ、常駐メモリの見かけが増える)。
    Tagger は使う側ごとに作る(1 つの Tagger を複数のスレッドで同時に使わない)。"""
    global _model
    with _model_lock:
        if _model is None:
            _model = MeCab.Model("-d " + _dict_dir().replace("\\", "\\\\") + " -r " + os.devnull)
        return _model.createTagger()


class Converter:
    def __init__(self):
        self.lock = threading.Lock()
        self.surface = tagger()  # 読み → 変換結果
        self.surface.parse("")

    def candidates(self, reading, n=10):
        """1つの文節の読みに対する候補(よく使う順)。ひらがな・カタカナも必ず入れる。
        記号・絵文字などは入れない(symbols.Extras で engine が差し込む)。"""
        with self.lock:
            out = self.surface.parseNBest(n, reading).replace(" \n", "\n").splitlines()
        seen = []
        for c in out + [reading, to_katakana(reading)]:
            c = c.strip()
            if c and c not in seen:
                seen.append(c)
        return dictfix.fix_candidates(reading, seen)

    def best(self, reading):
        """読みを 1 文節として変換した 1 位 (点数, 表記)。点数は Mozc のコストの符号を変えたもの(大きいほど良い)。
        区切り替え(splits.py)で、区切りの案どうしを比べるのに使う。自動の区切りで 2 文節以上になる読みは None。"""
        if len(self.segment(reading)) > 1:
            return None
        with self.lock:
            node, cost = self.surface.parseToNode(reading), 0
            while node:
                cost = node.cost  # 最後(文末)の値が道筋全体のコスト
                node = node.next
        return -float(cost), self.candidates(reading, 1)[0]

    def segment(self, kana):
        """読みを文節に分ける。内容語の後ろに続くかな書きの助詞・語尾などは前の文節にくっつける。"""
        from . import symbols as symbols_mod
        if symbols_mod.is_atomic_special(kana):
            return [kana]
        with self.lock:
            words, node = [], self.surface.parseToNode(kana)
            while node:
                if node.surface:
                    feat = node.feature if node.stat == MeCab.MECAB_NOR_NODE else node.surface
                    words.append((node.surface, feat))
                node = node.next
        segments = []
        for w, feat in words:
            # 2024 や ABC のような英数字の並びは 1 つに
            if segments and is_alnum_run(w) and is_alnum_run(segments[-1]):
                segments[-1] += w
            elif segments and w in FUNCTION_WORDS and is_kana(feat):
                segments[-1] += w
            else:
                segments.append(w)
        return segments or [kana]

    def convert(self, readings, auto=True):
        """readings: 文節の読みのリスト。auto なら1つの読みを自動で文節に区切る。[(読み, [候補...]), ...] を返す。"""
        if auto and len(readings) == 1:
            readings = self.segment(readings[0])
        return [(r, self.candidates(r)) for r in readings]

    def estimate_reading(self, text, known=None):
        """再変換用: 確定済みの文字列 text から読み(ひらがな)を推定する。
        known は {表記: 読み} の辞書(直近の確定・ユーザー辞書・学習辞書)。"""
        from . import symbols as symbols_mod
        from .romaji import to_hiragana
        if not text:
            return ""
        known = known or {}
        if text in known:
            return known[text]
        if not _has_kanji(text):
            return to_hiragana(text)

        table = symbols_mod.kanji_readings()
        voiced = dict(zip("かきくけこさしすせそたちつてとはひふへほ", "がぎぐげござじずぜぞだぢづでどばびぶべぼ"))
        hvoiced = dict(zip("はひふへほ", "ぱぴぷぺぽ"))

        def char_forms(ch, is_head):
            rs = sorted(table.get(ch, ()), key=lambda x: (len(x), x))[:10]
            if not rs:
                return []
            out = list(rs)
            for r in rs:
                if not is_head and r:
                    for mp in (voiced, hvoiced):
                        if r[0] in mp:
                            v = mp[r[0]] + r[1:]
                            if v not in out:
                                out.append(v)
                if len(r) >= 2 and r[-1] in "きくちつ":
                    t = r[:-1] + "っ"
                    if t not in out:
                        out.append(t)
            return out[:14]

        def solve_kanji_span(span):
            if span in known:
                return known[span]
            if span in _JUKUJIKUN:
                return _JUKUJIKUN[span]
            if len(span) == 1:
                forms = char_forms(span, True)
                for r in forms:
                    if span in self.candidates(r, n=15):
                        return r
                return forms[0] if forms else span
            if len(span) <= 3:
                pools = [char_forms(ch, idx == 0) for idx, ch in enumerate(span)]
                if all(pools):
                    beams = [""]
                    for p in pools:
                        beams = [b + r for b in beams for r in p][:120]
                    for cand_r in beams:
                        if span in self.candidates(cand_r, n=10):
                            return cand_r
            # 長い漢字列は 2 字ずつ区切って推定する
            out_r, k = [], 0
            while k < len(span):
                if k + 2 <= len(span):
                    sub = span[k:k + 2]
                    r2 = solve_kanji_span(sub) if len(span) > 2 else None
                    if r2 and sub in self.candidates(r2, n=10):
                        out_r.append(r2)
                        k += 2
                        continue
                out_r.append(solve_kanji_span(span[k]))
                k += 1
            return "".join(out_r)

        res, i, n = [], 0, len(text)
        while i < n:
            # まず known の最長一致を試す
            matched = False
            for L in range(min(12, n - i), 1, -1):
                sub = text[i:i + L]
                if sub in known:
                    res.append(known[sub])
                    i += L
                    matched = True
                    break
                if sub in _JUKUJIKUN:
                    res.append(_JUKUJIKUN[sub])
                    i += L
                    matched = True
                    break
            if matched:
                continue
            ch = text[i]
            if _has_kanji(ch):
                j = i + 1
                while j < n and _has_kanji(text[j]):
                    j += 1
                res.append(solve_kanji_span(text[i:j]))
                i = j
            else:
                res.append(to_hiragana(ch))
                i += 1
        return "".join(res)


_JUKUJIKUN = {
    "今日": "きょう", "明日": "あした", "昨日": "きのう", "一昨日": "おととい", "明後日": "あさって",
    "今年": "ことし", "去年": "きょねん", "昨年": "さくねん", "来年": "らいねん", "今月": "こんげつ",
    "先月": "せんげつ", "来月": "らいげつ", "今朝": "けさ", "今晩": "こんばん", "大人": "おとな",
    "一人": "ひとり", "二人": "ふたり", "二十歳": "はたち", "一日": "ついたち", "二十日": "はつか",
    "時計": "とけい", "眼鏡": "めがね", "部屋": "へや", "土産": "みやげ", "田舎": "いなか",
    "梅雨": "つゆ", "紅葉": "もみじ", "為替": "かわせ", "相撲": "すもう", "素人": "しろうと",
}

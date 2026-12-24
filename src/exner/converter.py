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
from .romaji import is_alnum_run, to_full, to_katakana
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
        extra = [reading, to_katakana(reading)]
        if reading.isascii() and reading.isalpha() and reading.islower():
            # 英字のまま残した英単語(english.py): 先頭だけ大文字・大文字・全角も選べるように
            extra += [reading.capitalize(), reading.upper(), to_full(reading)]
        for c in out + extra:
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

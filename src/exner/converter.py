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
    "ぞ", "さ", "わ", "て", "た", "だ", "ない", "ます", "です", "まし", "でし", "ませ", "ん", "う", "よう",
    "れる", "られる", "せる", "させる", "たい", "ば", "ながら", "けど", "けれど", "し", "ので", "のに", "って",
    "ちゃう", "じゃ", "かな", "かも", "でしょ", "でしょう", "だろ", "だろう", "ら", "り", "る", "れ", "ろ",
    "ず", "ぬ", "なかっ", "なく", "なけれ", "たら", "たり", "てる", "ている", "とか", "など", "なら",
    "ほど", "くらい", "ぐらい", "だけ", "しか", "こそ", "でも", "では", "には", "とは", "へは",
    "、", "。", "！", "？", "ー", "っ", "い", "く", "け", "さん", "ちゃん", "くん", "さま", "たち",
}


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

    def segment(self, kana):
        """読みを文節に分ける。内容語の後ろに続く助詞などは前の文節にくっつける。"""
        with self.lock:
            words, node = [], self.surface.parseToNode(kana)
            while node:
                if node.surface:
                    words.append(node.surface)
                node = node.next
        segments = []
        for w in words:
            # 2024 や ABC のような英数字の並びは 1 つに
            if segments and is_alnum_run(w) and is_alnum_run(segments[-1]):
                segments[-1] += w
            elif segments and w in FUNCTION_WORDS:
                segments[-1] += w
            else:
                segments.append(w)
        return segments or [kana]

    def convert(self, readings, auto=True):
        """readings: 文節の読みのリスト。auto なら1つの読みを自動で文節に区切る。[(読み, [候補...]), ...] を返す。"""
        if auto and len(readings) == 1:
            readings = self.segment(readings[0])
        return [(r, self.candidates(r)) for r in readings]

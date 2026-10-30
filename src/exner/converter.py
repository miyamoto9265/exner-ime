"""端末内のかな漢字変換 (Mozc の辞書を MeCab で引く。mozcpy 同梱の辞書を使う)。"""
import ctypes
import importlib.util
import os
import shutil
import sys
import threading

import MeCab

from .config import LOCAL
from .romaji import to_katakana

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

# 記号の候補(mozcpy の辞書には記号が入っていない)。かなの候補の後ろに足す
SYMBOLS = {
    "みぎ": "→", "ひだり": "←", "うえ": "↑", "した": "↓", "やじるし": "→←↑↓⇒⇔",
    "まる": "○●◎", "にじゅうまる": "◎", "さんかく": "△▲▽▼", "しかく": "□■◇◆", "ほし": "☆★", "ばつ": "×",
    "かける": "×", "わる": "÷", "ぷらす": "＋", "まいなす": "－", "いこーる": "＝", "ぱーせんと": "％",
    "こめ": "※", "おんぷ": "♪", "ゆうびん": "〒", "ど": "°℃", "えん": "¥", "どる": "＄", "ゆーろ": "€",
    "むげん": "∞", "るーと": "√", "ゆえに": "∴", "なぜなら": "∵",
    "あるふぁ": "αΑ", "べーた": "βΒ", "がんま": "γΓ", "でるた": "δΔ", "いぷしろん": "εΕ", "ぜーた": "ζΖ",
    "いーた": "ηΗ", "しーた": "θΘ", "いおた": "ιΙ", "かっぱ": "κΚ", "らむだ": "λΛ", "みゅー": "μΜ",
    "にゅー": "νΝ", "ぐざい": "ξΞ", "くさい": "ξΞ", "おみくろん": "οΟ", "ぱい": "πΠ", "ろー": "ρΡ",
    "しぐま": "σΣ", "たう": "τΤ", "うぷしろん": "υΥ", "ふぁい": "φΦ", "かい": "χΧ", "ぷさい": "ψΨ", "おめが": "ωΩ",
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
    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024) and " " not in buf.value:
        return buf.value
    copy = os.path.join(LOCAL, "dic")
    marker = os.path.join(copy, "tag-version.txt")
    if " " not in copy:
        src_marker = os.path.join(path, "tag-version.txt")
        if not (os.path.exists(marker) and open(marker).read() == open(src_marker).read()):
            shutil.copytree(path, copy, dirs_exist_ok=True)
        return copy
    raise RuntimeError(f"辞書の場所に空白が含まれています: {path}")


class Converter:
    def __init__(self):
        args = "-d " + _dict_dir().replace("\\", "\\\\") + " -r nul"
        self.lock = threading.Lock()
        self.surface = MeCab.Tagger(args)              # 読み → 変換結果
        self.wakati = MeCab.Tagger(args + " -Owakati")  # 読みを語に分ける
        for t in (self.surface, self.wakati):
            t.parse("")

    def candidates(self, reading, n=10):
        """1つの文節の読みに対する候補(よく使う順)。ひらがな・カタカナも必ず入れる。"""
        with self.lock:
            out = self.surface.parseNBest(n, reading).replace(" \n", "\n").splitlines()
        seen = []
        for c in out + [reading, to_katakana(reading), *SYMBOLS.get(reading, "")]:
            c = c.strip()
            if c and c not in seen:
                seen.append(c)
        return seen

    def segment(self, kana):
        """読みを文節に分ける。内容語の後ろに続く助詞などは前の文節にくっつける。"""
        with self.lock:
            words = self.wakati.parse(kana).split()
        segments = []
        for w in words:
            if segments and w in FUNCTION_WORDS:
                segments[-1] += w
            else:
                segments.append(w)
        return segments or [kana]

    def convert(self, readings, auto=True):
        """readings: 文節の読みのリスト。auto なら1つの読みを自動で文節に区切る。[(読み, [候補...]), ...] を返す。"""
        if auto and len(readings) == 1:
            readings = self.segment(readings[0])
        return [(r, self.candidates(r)) for r in readings]

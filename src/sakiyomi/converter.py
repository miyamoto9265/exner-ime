"""端末内のかな漢字変換 (Mozc の辞書を MeCab で引く。mozcpy 同梱の辞書を使う)。"""
import importlib.util
import os
import sys
import threading

import MeCab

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


def _dict_dir():
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "mozcpy", "dic")
    spec = importlib.util.find_spec("mozcpy")
    return os.path.join(list(spec.submodule_search_locations)[0], "dic")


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
        for c in out + [reading, to_katakana(reading)]:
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

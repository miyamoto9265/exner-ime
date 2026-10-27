"""端末内のかな漢字変換 (Mozc の辞書を MeCab で引く。mozcpy 同梱の辞書を使う)。"""
import ctypes
import importlib.util
import os
import shutil
import sys
import threading

import MeCab

from .config import LOCAL
from .local_lm import Candidates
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

NBEST = 50  # Mozc から取る変換結果の数(同じ表記が何度も出るので、候補はこれよりずっと少ない)
# 先頭に置く Mozc の変換結果の数。手元のモデルは候補を上から採点するので、ここより後ろの珍しい候補を
# 前に出すと、紛らわしい候補が増えて手元で決められる文節が減る(dev で 55% → 49%)
TOP = 10
SEP, EOS, READ = "\x1f", "\x1e", "\x1d"
PREFIXES = {"お", "ご", "おん"}


def _is_content(word):
    """漢字・カタカナ・英数字を含む語。ひらがなと記号だけの語は助詞や活用語尾とみなす。"""
    return any(ch.isalnum() and not "ぁ" <= ch <= "ゖ" for ch in word)


def _odd_split(words):
    """「か得る」「は死」のように、1文字のひらがなの語の後ろに内容語が続く変換結果。
    (「作り＋育てる」のような2語の変換は普通にあるので、語の数では判断しない)"""
    return (len(words) > 1 and len(words[0]) == 1 and not _is_content(words[0])
            and words[0] not in PREFIXES and _is_content(words[1]))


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
        # 読み → 変換結果。語ごとに「読み READ 表記 SEP」で出す
        # (MeCab は引数を空白で区切るので、区切りに空白は使えない)
        self.surface = MeCab.Tagger(
            args + f" --node-format=%m{READ}%H{SEP} --unk-format=%m{READ}%M{SEP} --eos-format={EOS}")
        self.wakati = MeCab.Tagger(args + " -Owakati")  # 読みを語に分ける
        for t in (self.surface, self.wakati):
            t.parse("")

    def candidates(self, reading, n=NBEST):
        """1つの文節の読みに対する候補(よく使う順)。ひらがな・カタカナも必ず入れる。
        1. Mozc の上位 TOP 件
        2. ひらがな・カタカナ
        3. Mozc のそれより後ろ(N-best の NBEST 件まで)
        4. Mozc の1位の先頭の内容語と同じ読みの、辞書にあるすべての語(後ろは1位のまま)。
           N-best に入らない珍しい語も、これで必ず選べる
        5. 「か得る」「は死」のような切り方の変換結果(1・3 から外して最後に回す)
        Mozc の1位は必ず先頭に残す。それぞれの中は Mozc の順(4 は辞書のコストの順)。
        手元のモデルが採点するのは 1・2 だけ(Candidates.scored)。"""
        with self.lock:
            out = self.surface.parseNBest(n, reading)
        top, rest, odd, first = [], [], [], None
        for i, parse in enumerate(out.split(EOS)):
            words = [w.strip().split(READ) for w in parse.split(SEP) if w.strip()]
            if not words:
                continue
            surfaces = [s for _, s in words]
            if first is None:
                first = words
            elif _odd_split(surfaces):
                odd.append("".join(surfaces))
                continue
            (top if i < TOP else rest).append("".join(surfaces))
        seen = Candidates()
        for c in top + [reading, to_katakana(reading)]:
            if c not in seen:
                seen.append(c)
        seen.scored = len(seen)
        for c in rest + self._dictionary_words(reading, first or []) + odd:
            if c not in seen:
                seen.append(c)
        return seen

    def _dictionary_words(self, reading, first):
        """first(Mozc の1位の [読み, 表記] の列)の先頭の内容語を、同じ読みの辞書の語に入れ替えたもの(よく使う順)。
        1位がひらがなだけなら、読み全体と、2文字以上の先頭の語(「ときには」の「とき」)を入れ替える。"""
        head = next((i + 1 for i, (_, s) in enumerate(first) if _is_content(s)), None)
        if head is None:
            heads = [len(first)] + ([1] if len(first) > 1 and len(first[0][0]) >= 2 else [])
        else:
            heads = [head]
        tails = {len("".join(r for r, _ in first[:h]).encode("utf-8")): "".join(s for _, s in first[h:])
                 for h in heads}
        lattice = MeCab.Lattice()
        lattice.set_sentence(reading)
        words = {}
        with self.lock:
            self.surface.parse(lattice)
            node = lattice.begin_nodes(0)
            while node:
                if node.length in tails and node.stat == 0:  # 0: 辞書にある語
                    w = node.feature + tails[node.length]
                    words[w] = min(node.wcost, words.get(w, node.wcost))
                node = node.bnext
        return sorted(words, key=words.get)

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

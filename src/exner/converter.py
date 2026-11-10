"""端末内のかな漢字変換 (Mozc の辞書を MeCab で引く。mozcpy 同梱の辞書を使う)。"""
import ctypes
import datetime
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

DATE_OFFSETS = {"おととい": -2, "きのう": -1, "さくじつ": -1, "きょう": 0, "ほんじつ": 0, "あした": 1, "あす": 1,
                "みょうにち": 1, "あさって": 2}
TIME_READINGS = {"いま", "げんざい"}


def _date_candidates(d):
    day = f"{d.month}月{d.day}日"
    week = "月火水木金土日"[d.weekday()]
    return [f"{d.year}年{day}({week})", f"{d.year}/{d.month:02d}/{d.day:02d}", f"{d.year}-{d.month:02d}-{d.day:02d}",
            f"令和{d.year - 2018}年{day}", f"{day}({week})"]


def _time_candidates(t):
    half = "午後" if t.hour >= 12 else "午前"
    return [f"{t.hour}:{t.minute:02d}", f"{half}{t.hour % 12}時{t.minute}分"]


def extra_candidates(reading, now=None):
    """辞書の外から足す候補(記号、今日の日付、今の時刻)。"""
    now = now or datetime.datetime.now()
    if reading in DATE_OFFSETS:
        return _date_candidates(now.date() + datetime.timedelta(days=DATE_OFFSETS[reading]))
    if reading in TIME_READINGS:
        return _time_candidates(now)
    return list(SYMBOLS.get(reading, ""))


def is_extra(reading, candidate):
    """extra_candidates の候補か(時刻は変わるので、読みと数字の有無で見る)。"""
    if reading in DATE_OFFSETS or reading in TIME_READINGS:
        return any(c.isdigit() for c in candidate)
    return candidate in SYMBOLS.get(reading, "")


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
        args = "-d " + _dict_dir().replace("\\", "\\\\") + " -r " + os.devnull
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
        for c in out + [reading, to_katakana(reading), *extra_candidates(reading)]:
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

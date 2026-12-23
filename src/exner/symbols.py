"""辞書の外から足す候補(記号・絵文字・顔文字・単漢字・数字・日付・時刻)と、その並べ方。

記号・絵文字・顔文字・単漢字は assets/symbols.json(tools/make_symbols.py で Mozc のデータから作る)から引く。
変換の候補(Mozc とモデルが決めたもの)の間に、決まった位置で差し込む(AI の並べ替えでは動かさない)。
  - 記号・数字・日付: 2 番目か 3 番目から PROMOTE 個ほど。読みがかなでない(記号や数字を打った)とき、
    または 1 位の語が記号の説明に出てくる(「やじるし」の 1 位「矢印」と「矢印(左)」など)ときは 2 番目、ほかは 3 番目
  - 絵文字: 6 番目あたりから EMOJI_PROMOTE 個まで
  - 残り(後ろに回した記号・絵文字、顔文字、単漢字)は、かな・カタカナより後ろ
"""
import datetime
import functools
import json
import logging
import re
import threading

from .config import resource_path

log = logging.getLogger(__name__)

PROMOTE = 3         # かなの読みで記号を前に出す数(残りは後ろ)。前に出すものを決めてある読みはその数
PROMOTE_TYPED = 8   # 記号を打ったとき(読みがかなでない)に前に出す数
EMOJI_POS = 5       # 絵文字を差し込む位置(0 始まり)
EMOJI_PROMOTE = 3   # 絵文字を前に出す数
COLOR = "\ufe0f"    # この印が後ろに付くとカラーの絵文字、無いと白黒の記号として描かれる (☀️ と ☀)
# カラーの絵文字があっても、文章の中では記号のまま使うもの(カラーに置き換えない)
KEEP_TEXT = set("©®™‼⁉〰〽㊗㊙ℹⓂ♀♂♠♣♥♦▶◀↔↕↖↗↘↙↩↪✔✖☑♾⚕")

FULL = {chr(c): chr(c + 0xFEE0) for c in range(0x21, 0x7F)}
FULL["~"] = "～"
HALF = {v: k for k, v in FULL.items()}
HIRAGANA = re.compile(r"[ぁ-ゖ]")

DATE_OFFSETS = {"おととい": -2, "きのう": -1, "さくじつ": -1, "きょう": 0, "ほんじつ": 0, "あした": 1, "あす": 1,
                "みょうにち": 1, "あさって": 2}
TIME_READINGS = {"いま", "げんざい"}

_data, _lock = None, threading.Lock()


def data():
    global _data
    with _lock:
        if _data is None:
            try:
                with open(resource_path("assets", "symbols.json"), encoding="utf-8") as f:
                    _data = json.load(f)
            except (OSError, ValueError):
                log.exception("could not load symbols")
                _data = {}
        return _data


@functools.lru_cache(maxsize=1)
def kanji_readings():
    """{漢字: その読みの集合}(単漢字の候補の表を逆に引く)。"""
    out = {}
    for reading, chars in data().get("kanji", {}).items():
        for c in chars:
            out.setdefault(c, set()).add(reading)
    return out


def normalize(reading):
    """記号の辞書を引く形に(全角の英数記号は半角、英字は小文字)。"""
    return "".join(HALF.get(c, c) for c in reading).lower()


# ---- 数字
KANJI_DIGITS = "〇一二三四五六七八九"


def kanji_number(n):
    """123 → 百二十三。"""
    if n == 0:
        return "〇"
    out = ""
    for unit, name in ((10 ** 12, "兆"), (10 ** 8, "億"), (10 ** 4, "万"), (1, "")):
        part, n = divmod(n, unit)
        if part:
            out += _under_10000(part) + name
    return out


def _under_10000(n):
    s = ""
    for unit, name in ((1000, "千"), (100, "百"), (10, "十")):
        d, n = divmod(n, unit)
        if d:
            s += ("" if d == 1 else KANJI_DIGITS[d]) + name
    return s + (KANJI_DIGITS[n] if n else "")


def number_candidates(reading):
    if not (reading.isascii() and reading.isdigit()) or len(reading) > 16:
        return []
    n = int(reading)
    out = [(reading, "[半] 数字"), (reading.translate(str.maketrans(HALF_DIGITS)), "[全] 数字")]
    if len(reading) >= 4 and not reading.startswith("0"):
        out.append((f"{n:,}", "3 桁区切り"))
    if not reading.startswith("0") or reading == "0":
        out.append((kanji_number(n), "漢数字"))
    digits = "".join(KANJI_DIGITS[int(c)] for c in reading)
    out.append((digits, "漢数字"))
    if 1 <= n <= 20 and not reading.startswith("0"):
        out.append((chr(0x2460 + n - 1), "丸数字"))
    elif 21 <= n <= 35:
        out.append((chr(0x3251 + n - 21), "丸数字"))
    elif 36 <= n <= 50:
        out.append((chr(0x32B1 + n - 36), "丸数字"))
    if 1 <= n <= 12 and not reading.startswith("0"):
        out += [(chr(0x2160 + n - 1), "ローマ数字(大文字)"), (chr(0x2170 + n - 1), "ローマ数字(小文字)")]
    return out


HALF_DIGITS = {str(i): chr(0xFF10 + i) for i in range(10)}


def width_candidates(reading):
    """英数記号だけの読み(全角でも半角でも): 半角と全角の両方。"""
    if not reading or not all(c in FULL or c in HALF for c in reading):
        return []
    half = "".join(HALF.get(c, c) for c in reading)
    full = "".join(FULL.get(c, c) for c in reading)
    return [(half, "[半]"), (full, "[全]")]


# ---- 日付と時刻
def _date_candidates(d):
    day = f"{d.month}月{d.day}日"
    week = "月火水木金土日"[d.weekday()]
    return [(f"{d.year}年{day}({week})", "日付"), (f"{d.year}/{d.month:02d}/{d.day:02d}", "日付"),
            (f"{d.year}-{d.month:02d}-{d.day:02d}", "日付"), (f"令和{d.year - 2018}年{day}", "日付"),
            (f"{day}({week})", "日付")]


def _time_candidates(t):
    half = "午後" if t.hour >= 12 else "午前"
    return [(f"{t.hour}:{t.minute:02d}", "時刻"), (f"{half}{t.hour % 12}時{t.minute}分", "時刻")]


def date_time_candidates(reading, now=None):
    now = now or datetime.datetime.now()
    if reading in DATE_OFFSETS:
        return _date_candidates(now.date() + datetime.timedelta(days=DATE_OFFSETS[reading]))
    if reading in TIME_READINGS:
        return _time_candidates(now)
    return []


class Extras:
    """1 つの読みに足す候補。front: 2〜3 番目に出す記号など、emoji: 絵文字、tail: 後ろに回すもの。
    notes: 候補 → 説明(候補ウィンドウに出す)。"""

    def __init__(self, reading, now=None):
        d = data()
        key = normalize(reading)
        self.reading = reading
        self.front = date_time_candidates(reading, now) + number_candidates(reading)
        symbols = [tuple(x) for x in d.get("symbols", {}).get(key, ())]
        if not self.front and not symbols:
            self.front = width_candidates(reading)
        emoji = [tuple(x) for x in d.get("emoji", {}).get(reading, ())]
        # 同じ絵柄のカラーの絵文字がある記号(☀ と ☀️)は、カラーのほうをその場所に出し、白黒は後ろに回す
        listed = {t for t, _ in emoji}
        self.mono = {t[0] for t in listed if len(t) == 2 and t[1] == COLOR} - KEEP_TEXT
        plain = [x for x in symbols if x[0] in self.mono]
        symbols = [(t + COLOR, "絵文字") if t in self.mono else (t, note) for t, note in symbols]
        k = d.get("promote", {}).get(key, PROMOTE) if HIRAGANA.search(reading) else PROMOTE_TYPED
        self.front += symbols[:k]
        tail = symbols[k:] + [tuple(x) for x in d.get("rare", {}).get(key, ())]
        ahead = {t for t, _ in symbols}
        emoji = [x for x in emoji if x[0] not in ahead]
        self.emoji = emoji[:EMOJI_PROMOTE]
        tail += emoji[EMOJI_PROMOTE:] + plain
        faces = d.get("emoticons", {}).get(reading, ())
        if reading == "かおもじ":
            self.front += [(f, "顔文字") for f in faces[:PROMOTE_TYPED]]
            faces = faces[PROMOTE_TYPED:]
        tail += [(f, "顔文字") for f in faces]
        tail += [(c, "") for c in d.get("kanji", {}).get(reading, "")]  # 単漢字
        self.tail = tail
        self.notes = {}
        for t, note in self.front + self.emoji + self.tail:
            self.notes.setdefault(t, note)

    def __contains__(self, cand):
        return cand in self.notes

    def __bool__(self):
        return bool(self.notes)

    def arrange(self, main, pinned=None):
        """main(変換の候補。モデルの順)に足す候補を差し込んだ並び。pinned(覚えた変換)は先頭に。"""
        if not self.notes:
            out = list(main)
        else:
            top = main[0] if main else ""
            # 前に出す記号・絵文字が変換の候補にもあれば、記号の位置に置く。単漢字などは変換の候補の位置のまま
            ahead = {t for t, _ in self.front + self.emoji}
            main = [c for i, c in enumerate(main) if i == 0 or c not in ahead and c not in self.mono]
            seen = set(main)

            def take(items):
                got = []
                for t, _ in items:
                    if t not in seen:
                        seen.add(t)
                        got.append(t)
                return got

            front, emoji, tail = take(self.front), take(self.emoji), take(self.tail)
            named = top and not HIRAGANA.search(top) and any(top in note for _, note in self.front)
            pos = 1 if not HIRAGANA.search(self.reading) or named else 2
            out = list(main)
            e = min(EMOJI_POS, len(out))
            out[e:e] = emoji
            p = min(pos, len(out))
            out[p:p] = front
            out += tail
        if pinned is not None and pinned in out:
            out.remove(pinned)
            out.insert(0, pinned)
        return out


def extras(reading, now=None):
    return Extras(reading, now)


@functools.lru_cache(maxsize=2000)
def _ahead(reading):
    e = Extras(reading)
    return frozenset(t for t, _ in e.front + e.emoji) | e.mono


def is_extra(reading, candidate):
    """前に差し込む候補(記号・絵文字・数字など)か。モデルの並べ替えの対象にしない。
    日付・時刻は変わるので、読みと数字の有無で見る。"""
    if reading in DATE_OFFSETS or reading in TIME_READINGS:
        return any(c.isdigit() for c in candidate)
    return candidate != reading and candidate in _ahead(reading)

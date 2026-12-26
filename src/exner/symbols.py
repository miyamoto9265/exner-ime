"""辞書の外から足す候補(記号・絵文字・顔文字・単漢字・数字・日付・時刻・和暦・郵便番号・計算・英語・異体字説明)。

記号・絵文字・顔文字・単漢字・異体字説明は assets/symbols.json(tools/make_symbols.py で Mozc のデータから作る)から引く。
郵便番号は assets/zipcode.json.gz、英単語は assets/english.json.gz から必要になったときだけ遅延読み込みする。
変換の候補(Mozc とモデルが決めたもの)の間に、決まった位置で差し込む(AI の並べ替えでは動かさない)。
"""
import ast
import calendar
import datetime
import functools
import gzip
import json
import logging
import operator
import re
import threading
import unicodedata

from .config import resource_path

log = logging.getLogger(__name__)

PROMOTE = 3         # かなの読みで記号を前に出す数(残りは後ろ)。前に出すものを決めてある読みはその数
PROMOTE_TYPED = 8   # 記号を打ったとき(読みがかなでない)に前に出す数
EMOJI_POS = 5       # 絵文字・英単語を差し込む位置(0 始まり)
EMOJI_PROMOTE = 3   # 絵文字を前に出す数
ENGLISH_PROMOTE = 2
COLOR = "\ufe0f"    # この印が後ろに付くとカラーの絵文字、無いと白黒の記号として描かれる (☀️ と ☀)
# カラーの絵文字があっても、文章の中では記号のまま使うもの(カラーに置き換えない)
KEEP_TEXT = set("©®™‼⁉〰〽㊗㊙ℹⓂ♀♂♠♣♥♦▶◀↔↕↖↗↘↙↩↪✔✖☑♾⚕")

FULL = {chr(c): chr(c + 0xFEE0) for c in range(0x21, 0x7F)}
FULL["~"] = "～"
HALF = {v: k for k, v in FULL.items()}
HALF["〜"] = "~"
HALF["−"] = "-"
HIRAGANA = re.compile(r"[ぁ-ゖ]")

DATE_OFFSETS = {"おととい": -2, "きのう": -1, "さくじつ": -1, "きょう": 0, "ほんじつ": 0, "あした": 1, "あす": 1,
                "みょうにち": 1, "あさって": 2}
YEAR_OFFSETS = {"おととし": -2, "きょねん": -1, "さくねん": -1, "ことし": 0, "ほんねん": 0, "らいねん": 1, "さらいねん": 2}
MONTH_OFFSETS = {"せんせんげつ": -2, "せんげつ": -1, "こんげつ": 0, "らいげつ": 1, "さらいげつ": 2}
WEEKDAY_MAP = {"げつようび": 0, "かようび": 1, "すいようび": 2, "もくようび": 3, "きんようび": 4, "どようび": 5, "にちようび": 6}
TIME_READINGS = {"いま", "げんざい"}

# 元号: (名前, 読み, 開始年, 終了年[進行中は 9999])
ERAS = (
    ("令和", "れいわ", 2019, 9999),
    ("平成", "へいせい", 1989, 2019),
    ("昭和", "しょうわ", 1926, 1989),
    ("大正", "たいしょう", 1912, 1926),
    ("明治", "めいじ", 1868, 1912),
)

_RE_ZIP_HYPHEN = re.compile(r"^〒?(\d{3})[-ー－](\d{4})$")
_RE_ZIP_PLAIN = re.compile(r"^〒(\d{7})$")
_RE_UNICODE = re.compile(r"^[uU][+＋]([0-9a-fA-F]{4,6})$")
_RE_SEIREKI = re.compile(r"^(\d{3,4})ねん$")
_RE_WAREKI = re.compile(r"^(れいわ|へいせい|しょうわ|たいしょう|めいじ)(\d{1,3}|がん)ねん$")
_RE_CALC = re.compile(r"^[0-9.+\-*/^%() ]+=$")

_data, _lock = None, threading.Lock()
_zip_data, _zip_lock = None, threading.Lock()
_eng_data, _eng_lock = None, threading.Lock()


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


def _zipcode_db():
    global _zip_data
    with _zip_lock:
        if _zip_data is None:
            try:
                with gzip.open(resource_path("assets", "zipcode.json.gz"), "rt", encoding="utf-8") as f:
                    _zip_data = json.load(f)
            except (OSError, ValueError):
                _zip_data = {"prefixes": [], "codes": {}}
        return _zip_data


def _english_db():
    global _eng_data
    with _eng_lock:
        if _eng_data is None:
            try:
                with gzip.open(resource_path("assets", "english.json.gz"), "rt", encoding="utf-8") as f:
                    _eng_data = json.load(f)
            except (OSError, ValueError):
                _eng_data = {}
        return _eng_data


@functools.lru_cache(maxsize=1)
def kanji_readings():
    """{漢字: その読みの集合}(単漢字の候補の表を逆に引く)。"""
    out = {}
    for reading, chars in data().get("kanji", {}).items():
        for c in chars:
            out.setdefault(c, set()).add(reading)
    return out


def variant_note(cand):
    """異体字・旧字体・紛らわしい記号の説明(例: '髙' → '高の異体字', '髙橋' → '髙: 高の異体字')。無ければ ''。"""
    if not cand:
        return ""
    vmap = data().get("variants") or {}
    if cand in vmap:
        return vmap[cand]
    if len(cand) <= 8:
        notes = []
        seen = set()
        for ch in cand:
            if ch in vmap and ch not in seen and ("異体字" in vmap[ch] or "旧字体" in vmap[ch] or "俗字" in vmap[ch]
                                                  or "印刷標準字体" in vmap[ch] or "別字" in vmap[ch]):
                seen.add(ch)
                notes.append(f"{ch}: {vmap[ch]}")
        if notes:
            return " / ".join(notes[:2])
    return ""


def normalize(reading):
    """記号の辞書を引く形に(全角の英数記号は半角、英字は小文字)。"""
    return "".join(HALF.get(c, c) for c in reading).lower()


def is_atomic_special(reading):
    """文節区切りで途中で割らずに 1 文節として扱う特殊読み(郵便番号・数式・西暦/和暦年・U+XXXX)か。"""
    if not reading:
        return False
    nfkc = unicodedata.normalize("NFKC", reading).replace("ー", "-")
    if _RE_ZIP_HYPHEN.match(nfkc) or _RE_ZIP_PLAIN.match(nfkc) or _RE_UNICODE.match(nfkc):
        return True
    if _RE_SEIREKI.match(nfkc) or _RE_WAREKI.match(nfkc):
        return True
    if _RE_CALC.match(nfkc.replace("×", "*").replace("÷", "/")) and any(op in nfkc for op in "+-*/^%×÷"):
        return True
    return False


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


HALF_DIGITS = {str(i): chr(0xFF10 + i) for i in range(10)}


def number_candidates(reading):
    norm = unicodedata.normalize("NFKC", reading)
    if not (norm.isascii() and norm.isdigit()) or len(norm) > 16:
        return []
    n = int(norm)
    out = [(norm, "[半] 数字"), (norm.translate(str.maketrans(HALF_DIGITS)), "[全] 数字")]
    if len(norm) >= 4 and not norm.startswith("0"):
        out.append((f"{n:,}", "3 桁区切り"))
    if not norm.startswith("0") or norm == "0":
        out.append((kanji_number(n), "漢数字"))
    digits = "".join(KANJI_DIGITS[int(c)] for c in norm)
    out.append((digits, "漢数字"))
    if 1 <= n <= 20 and not norm.startswith("0"):
        out.append((chr(0x2460 + n - 1), "丸数字"))
    elif 21 <= n <= 35:
        out.append((chr(0x3251 + n - 21), "丸数字"))
    elif 36 <= n <= 50:
        out.append((chr(0x32B1 + n - 36), "丸数字"))
    if 1 <= n <= 12 and not norm.startswith("0"):
        out += [(chr(0x2160 + n - 1), "ローマ数字(大文字)"), (chr(0x2170 + n - 1), "ローマ数字(小文字)")]
    return out


def width_candidates(reading):
    """英数記号だけの読み(全角でも半角でも): 半角と全角の両方。"""
    if not reading or not all(c in FULL or c in HALF for c in reading):
        return []
    half = "".join(HALF.get(c, c) for c in reading)
    full = "".join(FULL.get(c, c) for c in reading)
    return [(half, "[半]"), (full, "[全]")]


# ---- 郵便番号 → 住所
def zipcode_candidates(reading):
    """100-0001・〒100-0001・1000001 から住所候補を返す。"""
    nfkc = unicodedata.normalize("NFKC", reading).replace("ー", "-")
    code = None
    m = _RE_ZIP_HYPHEN.match(nfkc)
    if m:
        code = m.group(1) + m.group(2)
    else:
        m2 = _RE_ZIP_PLAIN.match(nfkc)
        if m2:
            code = m2.group(1)
        elif len(nfkc) == 7 and nfkc.isascii() and nfkc.isdigit():
            code = nfkc
    if not code:
        return []
    db = _zipcode_db()
    entries = db.get("codes", {}).get(code)
    if not entries:
        return []
    prefixes = db.get("prefixes", ())
    out = []
    for item in entries:
        if isinstance(item, list) and len(item) == 2 and 0 <= item[0] < len(prefixes):
            addr = prefixes[item[0]] + item[1]
        elif isinstance(item, str):
            addr = item
        else:
            continue
        out.append((addr, "住所"))
    return out


# ---- 数式計算 (1280*1.1= → 1408)
_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _eval_ast(node):
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value) if isinstance(node.value, float) else int(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _eval_ast(node.operand)
        return +v if isinstance(node.op, ast.UAdd) else -v
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        left = _eval_ast(node.left)
        right = _eval_ast(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > 1000 or (abs(left) > 1e6 and abs(right) > 20):
                raise ValueError("exponent too large")
        res = _SAFE_OPS[type(node.op)](left, right)
        if isinstance(res, complex) or abs(res) > 1e30:
            raise ValueError("out of range")
        return res
    raise ValueError("unsupported expression")


def calc_candidates(reading):
    """末尾に '=' が付いた四則演算・べき乗・括弧の数式を計算して候補に出す。"""
    nfkc = unicodedata.normalize("NFKC", reading).replace("×", "*").replace("÷", "/").replace("ー", "-").strip()
    if not _RE_CALC.match(nfkc):
        return []
    expr = nfkc[:-1].strip()
    if not expr or not any(ch.isdigit() for ch in expr) or not any(op in expr for op in "+-*/^%"):
        return []
    # 先頭だけの単項マイナス '-123=' は計算式ではなくただの数値
    if expr[0] in "+-" and not any(op in expr[1:] for op in "+-*/^%"):
        return []
    py_expr = expr.replace("^", "**")
    if "//" in expr or "**" in expr and "^" not in nfkc:
        pass
    try:
        tree = ast.parse(py_expr, mode="eval")
        val = _eval_ast(tree)
    except Exception:
        return []
    if isinstance(val, float):
        rounded = round(val, 10)
        if rounded == int(rounded) and abs(rounded) < 1e16:
            res = str(int(rounded))
        else:
            res = f"{rounded:.10f}".rstrip("0").rstrip(".")
    else:
        res = str(val)
    return [(res, "計算"), (f"{expr}={res}", "計算")]


# ---- Unicode コードポイント (U+301C → 〜)
def unicode_candidates(reading):
    nfkc = unicodedata.normalize("NFKC", reading).strip()
    m = _RE_UNICODE.match(nfkc)
    if not m:
        return []
    cp = int(m.group(1), 16)
    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
        return []
    ch = chr(cp)
    if not ch.isprintable():
        return []
    return [(ch, f"U+{cp:04X}")]


# ---- 日付・時刻・西暦⇔和暦
def _era_strings(year):
    out = []
    for name, _yomi, start, end in ERAS:
        if start <= year <= end:
            n = year - start + 1
            out.append(f"{name}{'元' if n == 1 else n}年")
    return out


def _date_candidates(d):
    day = f"{d.month}月{d.day}日"
    week = "月火水木金土日"[d.weekday()]
    eras = _era_strings(d.year)
    era_day = [(f"{eras[0]}{day}", "日付")] if eras else []
    return [(f"{d.year}年{day}({week})", "日付"), (f"{d.year}/{d.month:02d}/{d.day:02d}", "日付"),
            (f"{d.year}-{d.month:02d}-{d.day:02d}", "日付"), *era_day,
            (f"{day}({week})", "日付")]


def _time_candidates(t):
    half = "午後" if t.hour >= 12 else "午前"
    return [(f"{t.hour}:{t.minute:02d}", "時刻"), (f"{half}{t.hour % 12}時{t.minute}分", "時刻")]


def era_candidates(reading):
    """西暦→和暦(2026ねん → 令和8年)と和暦→西暦(れいわ8ねん → 2026年)。"""
    nfkc = unicodedata.normalize("NFKC", reading)
    m = _RE_SEIREKI.match(nfkc)
    if m:
        year = int(m.group(1))
        eras = _era_strings(year)
        return [(f"{year}年", "西暦"), *[(e, "和暦") for e in eras]] if eras else []
    mw = _RE_WAREKI.match(nfkc)
    if mw:
        yomi, num_s = mw.group(1), mw.group(2)
        n = 1 if num_s == "がん" else int(num_s)
        if n < 1:
            return []
        for name, er_yomi, start, _end in ERAS:
            if er_yomi == yomi:
                year = start + n - 1
                era_label = f"{name}{'元' if n == 1 else n}年"
                return [(f"{year}年", "西暦"), (era_label, "和暦")]
    return []


def date_time_candidates(reading, now=None):
    now = now or datetime.datetime.now()
    if reading in DATE_OFFSETS:
        return _date_candidates(now.date() + datetime.timedelta(days=DATE_OFFSETS[reading]))
    if reading in TIME_READINGS:
        return _time_candidates(now)
    if reading in YEAR_OFFSETS:
        y = now.year + YEAR_OFFSETS[reading]
        eras = _era_strings(y)
        return [(f"{y}年", "年"), *[(e, "和暦") for e in eras], (str(y), "西暦")]
    if reading in MONTH_OFFSETS:
        total = (now.year * 12 + (now.month - 1)) + MONTH_OFFSETS[reading]
        y, m0 = divmod(total, 12)
        m = m0 + 1
        last_day = calendar.monthrange(y, m)[1]
        return [(f"{m}月", "月"), (f"{y}年{m}月", "年月"), (f"{y}/{m:02d}", "年月"),
                (f"{m}月{last_day}日", "月末")]
    if reading in WEEKDAY_MAP:
        target_wd = WEEKDAY_MAP[reading]
        diff = (target_wd - now.date().weekday()) % 7
        if diff == 0:
            diff = 7
        d = now.date() + datetime.timedelta(days=diff)
        w = "月火水木金土日"[target_wd]
        return [(f"{d.month}月{d.day}日({w})", "日付"), (f"{d.year}/{d.month:02d}/{d.day:02d}", "日付")]
    return era_candidates(reading)


def english_candidates(reading):
    """かな読み → 英単語候補(ぱいそん → Python 等)。"""
    if not reading or not HIRAGANA.search(reading):
        return []
    words = _english_db().get(reading)
    if not words:
        return []
    return [(w, "英語") for w in words]


class Extras:
    """1 つの読みに足す候補。front: 2〜3 番目に出す記号など、emoji: 絵文字・英語、tail: 後ろに回すもの。
    notes: 候補 → 説明(候補ウィンドウに出す)。"""

    def __init__(self, reading, now=None, calc_enabled=True):
        d = data()
        key = normalize(reading)
        self.reading = reading
        calc = calc_candidates(reading) if calc_enabled else []
        uni = unicode_candidates(reading)
        nfkc = unicodedata.normalize("NFKC", reading).replace("ー", "-")
        is_explicit_zip = bool(_RE_ZIP_HYPHEN.match(nfkc) or _RE_ZIP_PLAIN.match(nfkc))
        zips = zipcode_candidates(reading)
        front_zips = zips if is_explicit_zip else []
        tail_zips = [] if is_explicit_zip else zips

        self.front = calc + uni + front_zips + date_time_candidates(reading, now) + number_candidates(reading) + tail_zips
        symbols = [tuple(x) for x in d.get("symbols", {}).get(key, ())]
        if not self.front and not symbols:
            self.front = width_candidates(reading)
        emoji = [tuple(x) for x in d.get("emoji", {}).get(reading, ())]
        eng = english_candidates(reading)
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
        self.emoji = eng[:ENGLISH_PROMOTE] + emoji[:EMOJI_PROMOTE]
        tail += eng[ENGLISH_PROMOTE:] + emoji[EMOJI_PROMOTE:] + plain
        faces = d.get("emoticons", {}).get(reading, ())
        if reading == "かおもじ":
            self.front += [(f, "顔文字") for f in faces[:PROMOTE_TYPED]]
            faces = faces[PROMOTE_TYPED:]
        tail += [(f, "顔文字") for f in faces]
        vmap = d.get("variants") or {}
        tail += [(c, vmap.get(c, "")) for c in d.get("kanji", {}).get(reading, "")]  # 単漢字(異体字説明つき)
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


def extras(reading, now=None, calc_enabled=True):
    return Extras(reading, now, calc_enabled=calc_enabled)


@functools.lru_cache(maxsize=2000)
def _ahead(reading):
    e = Extras(reading)
    return frozenset(t for t, _ in e.front + e.emoji) | e.mono


def is_extra(reading, candidate):
    """前に差し込む候補(記号・絵文字・数字・住所・計算など)か。モデルの並べ替えの対象にしない。"""
    if (reading in DATE_OFFSETS or reading in TIME_READINGS or reading in YEAR_OFFSETS
            or reading in MONTH_OFFSETS or reading in WEEKDAY_MAP or era_candidates(reading)):
        return any(c.isdigit() for c in candidate) or any(name in candidate for name, *_ in ERAS)
    return candidate != reading and candidate in _ahead(reading)

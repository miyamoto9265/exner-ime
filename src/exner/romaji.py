"""ローマ字 → ひらがな。"""

import unicodedata

ROMAJI = {
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "sa": "さ", "si": "し", "shi": "し", "su": "す", "se": "せ", "so": "そ",
    "ta": "た", "ti": "ち", "chi": "ち", "tu": "つ", "tsu": "つ", "te": "て", "to": "と",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "hu": "ふ", "fu": "ふ", "he": "へ", "ho": "ほ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wo": "を", "wi": "うぃ", "we": "うぇ", "nn": "ん", "n'": "ん", "xn": "ん",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "za": "ざ", "zi": "じ", "ji": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "da": "だ", "di": "ぢ", "du": "づ", "de": "で", "do": "ど",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "ja": "じゃ", "ju": "じゅ", "je": "じぇ", "jo": "じょ",
    "sha": "しゃ", "shu": "しゅ", "she": "しぇ", "sho": "しょ",
    "cha": "ちゃ", "chu": "ちゅ", "che": "ちぇ", "cho": "ちょ",
    "tha": "てゃ", "thi": "てぃ", "thu": "てゅ", "the": "てぇ", "tho": "てょ",
    "dha": "でゃ", "dhi": "でぃ", "dhu": "でゅ", "dhe": "でぇ", "dho": "でょ",
    "wha": "うぁ", "whi": "うぃ", "whu": "う", "whe": "うぇ", "who": "うぉ", "wu": "う", "ye": "いぇ",
    "qa": "くぁ", "qi": "くぃ", "qu": "く", "qe": "くぇ", "qo": "くぉ",
    "kwa": "くぁ", "kwi": "くぃ", "kwe": "くぇ", "kwo": "くぉ", "gwa": "ぐぁ", "gwi": "ぐぃ", "gwe": "ぐぇ", "gwo": "ぐぉ",
    "ca": "か", "ci": "し", "cu": "く", "ce": "せ", "co": "こ",
    "twu": "とぅ", "dwu": "どぅ", "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
    "xa": "ぁ", "xi": "ぃ", "xu": "ぅ", "xe": "ぇ", "xo": "ぉ", "xtu": "っ", "xtsu": "っ",
    "xya": "ゃ", "xyu": "ゅ", "xyo": "ょ", "xwa": "ゎ",
    "la": "ぁ", "li": "ぃ", "lu": "ぅ", "le": "ぇ", "lo": "ぉ", "ltu": "っ", "ltsu": "っ",
    "lya": "ゃ", "lyu": "ゅ", "lyo": "ょ", "lwa": "ゎ",
    "-": "ー", ",": "、", ".": "。", "/": "・", "[": "「", "]": "」", "?": "？", "!": "！",
    # ほかの記号は全角で入れる(変換すると半角も選べる)。Google 日本語入力・MS-IME の既定と同じ
    "~": "～", ":": "：", ";": "；", "@": "＠", "#": "＃", "$": "＄", "%": "％", "&": "＆", "*": "＊",
    "(": "（", ")": "）", "+": "＋", "=": "＝", "^": "＾", "|": "｜", "\\": "￥", "_": "＿", "<": "＜", ">": "＞",
    "{": "｛", "}": "｝", '"': "”", "'": "’", "`": "｀",
    # z と組み合わせる記号(Google 日本語入力と同じ)
    "zh": "←", "zj": "↓", "zk": "↑", "zl": "→", "z-": "〜", "z.": "…", "z,": "‥", "z/": "・", "z[": "『", "z]": "』",
}
# 日本語入力中に打った小文字の英字(かなにならないもの)は全角で入れる(変換すると半角も選べる)。
# 大文字は英語の語なので半角のまま。数字も半角のまま(表記の方針)
FULL_LETTERS = str.maketrans({chr(c): chr(c + 0xFEE0) for c in [*range(0x41, 0x5B), *range(0x61, 0x7B)]})


def full_letters(s):
    return s.translate(FULL_LETTERS)


def is_alnum_run(s):
    """英数字だけ(半角・全角)。2024 や ABC、ＡＢＣ を 1 つの文節にまとめるのに使う。"""
    return bool(s) and all(c.isalnum() and (c.isascii() or "\uff10" <= c <= "\uff5a") for c in s)


# 数字のすぐ後の . , - / : は半角のまま(1.5、1,000、090-1234、12/4、10:30)
AFTER_DIGIT = set(".,-/:")
for _c, _row in {"k": "き", "s": "し", "t": "ち", "n": "に", "h": "ひ", "m": "み", "r": "り",
                 "g": "ぎ", "z": "じ", "d": "ぢ", "b": "び", "p": "ぴ", "c": "ち", "j": "じ"}.items():
    for _v, _small in (("a", "ゃ"), ("u", "ゅ"), ("o", "ょ"), ("e", "ぇ"), ("i", "ぃ")):
        ROMAJI.setdefault(f"{_c}y{_v}", _row + _small)
PREFIXES = {k[:i] for k in ROMAJI for i in range(1, len(k))}


# かな → ローマ字(元のキー列が分からないときに F9・F10 で使う)。訓令式より、よく打つ綴りを優先する
TO_ROMAJI = {}
for _k, _v in sorted(ROMAJI.items(), key=lambda kv: (len(kv[0]), kv[0])):
    if _k[0] not in "xlqcw" or _k in ("wa", "wo"):
        TO_ROMAJI.setdefault(_v, _k)
for _v, _k in (("し", "shi"), ("ち", "chi"), ("つ", "tsu"), ("ふ", "fu"), ("じ", "ji"), ("ん", "nn"),
               ("しゃ", "sha"), ("しゅ", "shu"), ("しょ", "sho"), ("ちゃ", "cha"), ("ちゅ", "chu"), ("ちょ", "cho"),
               ("じゃ", "ja"), ("じゅ", "ju"), ("じょ", "jo"), ("っ", "xtu"), ("ゃ", "xya"), ("ゅ", "xyu"), ("ょ", "xyo"),
               ("ぁ", "xa"), ("ぃ", "xi"), ("ぅ", "xu"), ("ぇ", "xe"), ("ぉ", "xo"), ("ゎ", "xwa")):
    TO_ROMAJI[_v] = _k


def kana_to_romaji(kana):
    """かなをローマ字に戻す(半角)。っ は次の子音を重ねる。かなでない文字は半角にして(できれば)そのまま。"""
    kana = to_hiragana(kana)
    out, i = [], 0
    while i < len(kana):
        two, one = kana[i:i + 2], kana[i]
        if two in TO_ROMAJI and len(two) == 2:
            r, i = TO_ROMAJI[two], i + 2
        elif one == "っ" and i + 1 < len(kana) and (kana_to_romaji(kana[i + 1:i + 3])[:1] or "a") not in "aiueon-":
            out.append(kana_to_romaji(kana[i + 1:i + 3])[0])
            i += 1
            continue
        else:
            r = TO_ROMAJI.get(one)
            if r is None:
                r = chr(ord(one) - 0xFEE0) if "\uff01" <= one <= "\uff5e" else one
            i += 1
        out.append(r)
    return "".join(out)


class Romaji:
    """打ったローマ字をかなにする。F9・F10(英数に戻す)のために、かなごとに元のキー列も残す。
    auto_english なら、ローマ字で読めない所にある英単語を英字のまま残す(english.py。pushshita → pushした)。"""

    def __init__(self, auto_english=False):
        self._kana, self.pending = "", ""
        self.chunks = []  # [かな, 打ったキー列] の並び。つなげると kana になる(外から kana を書き換えたら捨てる)
        self.auto_english = auto_english

    @property
    def kana(self):
        return self._kana

    @kana.setter
    def kana(self, value):
        if value != self._kana:
            self._kana, self.chunks = value, []

    def _add(self, kana, raw):
        if "".join(k for k, _ in self.chunks) != self._kana:
            self.chunks = [[self._kana, kana_to_romaji(self._kana)]] if self._kana else []
        self._kana += kana
        self.chunks.append([kana, raw])

    def feed(self, ch):
        self._feed(ch)
        self._english()

    def _feed(self, ch):
        if not self.pending and ch in AFTER_DIGIT and self.kana[-1:].isascii() and self.kana[-1:].isdigit():
            self._add(ch, ch)
            return
        self.pending += ch
        while self.pending:
            p = self.pending
            if p in ROMAJI and p not in PREFIXES:
                self._add(ROMAJI[p], p)
                self.pending = ""
            elif p in PREFIXES or p in ROMAJI:  # まだ続きがありうる("n" など)
                return
            elif len(p) >= 2 and p[0] == p[1] and p[0] not in "aiueon":
                self._add("っ", p[0])
                self.pending = p[1:]
            elif p[0] == "n":
                self._add("ん", "n")
                self.pending = p[1:]
            elif p[:-1] in ROMAJI:
                self._add(ROMAJI[p[:-1]], p[:-1])
                self.pending = p[-1]
            else:
                self._add(full_letters(p[0]), p[0])
                self.pending = p[1:]

    def flush(self):
        if self.pending:
            self._add("ん" if self.pending == "n" else full_letters(self.pending), self.pending)
        self.pending = ""
        self._english()
        return self.kana

    def _consistent(self):
        return "".join(k for k, _ in self.chunks) == self._kana

    def _english(self):
        """英単語を見分けて、かなの並びを書き換える(auto_english のときだけ)。"""
        if not self.auto_english or not self.chunks or not self._consistent():
            return
        from . import english
        # 見直すのは後ろの WINDOW 字分だけ(英単語は長くて 24 字。前の方の判定は打ち足しても変わらない。
        # 全部を毎回見直すと、続けて打った長い文で 1 キーに 30ms ほどかかった)
        head, size = len(self.chunks), 0
        while head > 0 and size < english.WINDOW:
            head -= 1
            size += len(self.chunks[head][1])
        new = english.detect(self.chunks[head:], pending=self.pending, continued=head > 0)
        if new is not None:
            self.chunks = self.chunks[:head] + new
            self._kana = "".join(k for k, _ in self.chunks)

    def japanese(self, start=0, end=None):
        """読みの start〜end 文字目を、英単語を見分けずにローマ字だけで読んだかな(F6〜F8 用)。"""
        part = self.kana[start:end]
        if not has_english(part):
            return part
        r = Romaji()
        for c in self.raw(start, len(self.kana) if end is None else end):
            r.feed(c)
        return r.flush()

    def backspace(self):
        if self.pending:
            self.pending = self.pending[:-1]
            return
        if not self._kana:
            return
        if "".join(k for k, _ in self.chunks) == self._kana and self.chunks:
            k, r = self.chunks[-1]
            if k == r and len(k) > 1 and k.isascii():  # 英字にした語の最後の字を消した: 残りはローマ字で読み直す
                rest = Romaji()
                for c in r[:-1]:
                    rest.feed(c)
                rest.flush()
                self.chunks[-1:] = rest.chunks
                self._kana = "".join(k for k, _ in self.chunks)
                return
            if len(k) > 1:  # しゃ の ゃ だけ消した: 残りの し は ローマ字に戻して覚え直す
                self.chunks[-1] = [k[:-1], kana_to_romaji(k[:-1])]
            else:
                self.chunks.pop()
            self._kana = self._kana[:-1]
        else:
            self.kana = self._kana[:-1]

    def add_letter(self, ch):
        """大文字を足す。英語の語(IME など)なので半角のまま(変換すると全角も選べる)。"""
        self.flush()
        self._add(ch, ch)

    def raw(self, start=0, end=None):
        """読みの start〜end 文字目を打ったときのキー列(半角)。分からないところはかなから戻す。"""
        kana = self.kana + full_letters(self.pending)
        end = len(kana) if end is None else end
        chunks = self.chunks if "".join(k for k, _ in self.chunks) == self._kana else []
        out, at = [], 0
        for k, r in chunks + ([[full_letters(self.pending), self.pending]] if self.pending else []):
            a, b = max(start, at), min(end, at + len(k))
            if a < b:
                out.append(r if (a, b) == (at, at + len(k)) else kana_to_romaji(k[a - at:b - at]))
            at += len(k)
        if not chunks and start < len(self._kana):
            out.insert(0, kana_to_romaji(self._kana[start:min(end, len(self._kana))]))
        return "".join(out)

    def text(self):
        """入力中の表示。打ちかけのローマ字も、確定したときと同じ全角で見せる。
        打ちかけの分で英単語が終わるなら(commi＋t)、確定したときと同じ英字で見せる。"""
        if self.auto_english and self.pending and self.pending.isascii() and self.pending.isalpha():
            peek = Romaji(auto_english=True)
            peek._kana, peek.chunks, peek.pending = self._kana, [list(c) for c in self.chunks], self.pending
            peek.flush()
            last = peek.chunks[-1] if peek.chunks else ["", ""]
            if peek._consistent() and last[0] == last[1] and last[1].endswith(self.pending):
                return peek.kana
        return self.kana + full_letters(self.pending)

    def empty(self):
        return not self.kana and not self.pending


def has_english(s):
    """英単語として英字のまま残した所(半角の小文字)を含むか。"""
    return any("a" <= c <= "z" for c in s)


def to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


# 全角カタカナ → 半角カタカナ(F8)。濁点・半濁点は 2 文字に分ける。半角にないもの(ヮ・ヵ など)は全角のまま
HALF_KANA = {}
for _c in range(0xFF61, 0xFFA0):
    _full = unicodedata.normalize("NFKC", chr(_c))
    if len(_full) == 1:
        HALF_KANA.setdefault(_full, chr(_c))
HALF_KANA.update({"\u3099": "\uff9e", "\u309a": "\uff9f", "\u309b": "\uff9e", "\u309c": "\uff9f"})


def to_half(s):
    """半角にする(F8・F10): カタカナ・ひらがなは半角カタカナに、全角の英数・記号は半角に。"""
    out = []
    for c in unicodedata.normalize("NFD", to_katakana(s)):
        if "\uff01" <= c <= "\uff5e":
            out.append(chr(ord(c) - 0xFEE0))
        else:
            out.append(HALF_KANA.get(c, c))
    return unicodedata.normalize("NFC", "".join(out))


def to_full(s):
    """半角の英数・記号を全角にする(F9)。"""
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in s)


def to_katakana(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)

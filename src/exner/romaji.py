"""ローマ字 → ひらがな。"""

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


class Romaji:
    def __init__(self):
        self.kana, self.pending = "", ""

    def feed(self, ch):
        if not self.pending and ch in AFTER_DIGIT and self.kana[-1:].isascii() and self.kana[-1:].isdigit():
            self.kana += ch
            return
        self.pending += ch
        while self.pending:
            p = self.pending
            if p in ROMAJI and p not in PREFIXES:
                self.kana += ROMAJI[p]
                self.pending = ""
            elif p in PREFIXES or p in ROMAJI:  # まだ続きがありうる("n" など)
                return
            elif len(p) >= 2 and p[0] == p[1] and p[0] not in "aiueon":
                self.kana += "っ"
                self.pending = p[1:]
            elif p[0] == "n":
                self.kana += "ん"
                self.pending = p[1:]
            elif p[:-1] in ROMAJI:
                self.kana += ROMAJI[p[:-1]]
                self.pending = p[-1]
            else:
                self.kana += full_letters(p[0])
                self.pending = p[1:]

    def flush(self):
        self.kana += "ん" if self.pending == "n" else full_letters(self.pending)
        self.pending = ""
        return self.kana

    def backspace(self):
        if self.pending:
            self.pending = self.pending[:-1]
        else:
            self.kana = self.kana[:-1]

    def add_letter(self, ch):
        """大文字を足す。英語の語(IME など)なので半角のまま(変換すると全角も選べる)。"""
        self.flush()
        self.kana += ch

    def text(self):
        """入力中の表示。打ちかけのローマ字も、確定したときと同じ全角で見せる。"""
        return self.kana + full_letters(self.pending)

    def empty(self):
        return not self.kana and not self.pending


def to_katakana(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)

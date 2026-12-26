"""ローマ字 → ひらがな(未確定カーソル移動・句読点/文字幅設定・カスタムローマ字表対応)。"""

import os
import unicodedata

from .config import ROMAJI_TABLE_PATH
from .kana_input import combine

ROMAJI = {
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "sa": "さ", "si": "し", "shi": "し", "su": "す", "se": "せ", "so": "そ",
    "ta": "た", "ti": "ち", "chi": "ち", "tu": "つ", "tsu": "つ", "te": "て", "to": "と",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "hu": "ふ", "fu": "ふ", "he": "へ", "ho": "ほ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yi": "い", "yu": "ゆ", "ye": "いぇ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wo": "を", "wi": "うぃ", "we": "うぇ", "wu": "う",
    "wyi": "ゐ", "wye": "ゑ",
    "nn": "ん", "n'": "ん", "xn": "ん",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "za": "ざ", "zi": "じ", "ji": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "da": "だ", "di": "ぢ", "du": "づ", "de": "で", "do": "ど",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "fwa": "ふぁ", "fwi": "ふぃ", "fwu": "ふぅ", "fwe": "ふぇ", "fwo": "ふぉ",
    "hwa": "ふぁ", "hwi": "ふぃ", "hwe": "ふぇ", "hwo": "ふぉ",
    "ja": "じゃ", "ju": "じゅ", "je": "じぇ", "jo": "じょ",
    "sha": "しゃ", "shu": "しゅ", "she": "しぇ", "sho": "しょ",
    "cha": "ちゃ", "chu": "ちゅ", "che": "ちぇ", "cho": "ちょ",
    "tha": "てゃ", "thi": "てぃ", "thu": "てゅ", "the": "てぇ", "tho": "てょ",
    "dha": "でゃ", "dhi": "でぃ", "dhu": "でゅ", "dhe": "でぇ", "dho": "でょ",
    "wha": "うぁ", "whi": "うぃ", "whu": "う", "whe": "うぇ", "who": "うぉ",
    "qa": "くぁ", "qi": "くぃ", "qu": "く", "qe": "くぇ", "qo": "くぉ",
    "qwa": "くぁ", "qwi": "くぃ", "qwu": "くぅ", "qwe": "くぇ", "qwo": "くぉ",
    "kwa": "くぁ", "kwi": "くぃ", "kwu": "くぅ", "kwe": "くぇ", "kwo": "くぉ",
    "gwa": "ぐぁ", "gwi": "ぐぃ", "gwu": "ぐぅ", "gwe": "ぐぇ", "gwo": "ぐぉ",
    "swa": "すぁ", "swi": "すぃ", "swu": "すぅ", "swe": "すぇ", "swo": "すぉ",
    "twa": "とぁ", "twi": "とぃ", "twu": "とぅ", "twe": "とぇ", "two": "とぉ",
    "dwa": "どぁ", "dwi": "どぃ", "dwu": "どぅ", "dwe": "どぇ", "dwo": "どぉ",
    "ca": "か", "ci": "し", "cu": "く", "ce": "せ", "co": "こ",
    "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
    "xa": "ぁ", "xi": "ぃ", "xu": "ぅ", "xe": "ぇ", "xo": "ぉ", "xtu": "っ", "xtsu": "っ",
    "xya": "ゃ", "xyi": "ぃ", "xyu": "ゅ", "xye": "ぇ", "xyo": "ょ", "xwa": "ゎ",
    "xka": "ヵ", "xke": "ヶ",
    "la": "ぁ", "li": "ぃ", "lu": "ぅ", "le": "ぇ", "lo": "ぉ", "ltu": "っ", "ltsu": "っ",
    "lya": "ゃ", "lyi": "ぃ", "lyu": "ゅ", "lye": "ぇ", "lyo": "ょ", "lwa": "ゎ",
    "lka": "ヵ", "lke": "ヶ",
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
FULL_DIGITS_TRANS = str.maketrans({chr(c): chr(c + 0xFEE0) for c in range(0x30, 0x3A)})


def full_letters(s):
    return s.translate(FULL_LETTERS)


def is_alnum_run(s):
    """英数字だけ(半角・全角)。2024 や ABC、ＡＢＣ を 1 つの文節にまとめるのに使う。"""
    return bool(s) and all(c.isalnum() and (c.isascii() or "\uff10" <= c <= "\uff5a") for c in s)


# 数字のすぐ後の . , - / : は半角のまま(1.5、1,000、090-1234、12/4、10:30)
AFTER_DIGIT = set(".,-/:")
# symbol_width="half" のときに半角で入れる記号(句読点・長音 -・括弧 []・スラッシュ / は個別の設定に従う)
HALF_WIDTHABLE_SYMBOLS = set("?!:;@#$%^&*()+=" + "^|\\_<>'\"`{}")

PUNCT_CHARS = {
    "ten_maru": ("、", "。"),
    "comma_period": ("，", "．"),
    "ten_period": ("、", "．"),
    "comma_maru": ("，", "。"),
}

for _c, _row in {"k": "き", "s": "し", "t": "ち", "n": "に", "h": "ひ", "m": "み", "r": "り",
                 "g": "ぎ", "z": "じ", "d": "ぢ", "b": "び", "p": "ぴ", "c": "ち", "j": "じ",
                 "f": "ふ", "v": "ゔ", "q": "く"}.items():
    for _v, _small in (("a", "ゃ"), ("u", "ゅ"), ("o", "ょ"), ("e", "ぇ"), ("i", "ぃ")):
        ROMAJI.setdefault(f"{_c}y{_v}", _row + _small)
PREFIXES = {k[:i] for k in ROMAJI for i in range(1, len(k))}

# カスタムローマ字表キャッシュ: (path, mtime) -> (table, prefixes)
# table は {入力: (出力文字列, 次に残す pending)}
_DEFAULT_TABLE = {k: (v, "") for k, v in ROMAJI.items()}
_custom_cache = None


def parse_romaji_tsv(text):
    """Google 日本語入力 / Mozc 互換のローマ字表(入力<TAB>出力[<TAB>次の入力])を読み込む。
    先頭近くに '# replace' があれば既定の表を空にして置き換え、無ければ既定の表に上書き追加する。"""
    replace = False
    entries = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        if line.lstrip().startswith("#"):
            if line.lstrip()[1:].strip().lower() == "replace":
                replace = True
            continue
        cols = line.split("\t")
        if len(cols) < 2 or not cols[0]:
            continue
        seq = cols[0]
        out = cols[1]
        nxt = cols[2] if len(cols) >= 3 else ""
        entries.append((seq, out, nxt))
    table = {} if replace else dict(_DEFAULT_TABLE)
    for seq, out, nxt in entries:
        if out == "" and nxt == "":
            table.pop(seq, None)
        else:
            table[seq] = (out, nxt)
    prefixes = {k[:i] for k in table for i in range(1, len(k))}
    return table, prefixes


def active_romaji_table(path=None):
    """有効なローマ字表 (table, prefixes) を返す。カスタム表ファイルが無ければ既定の表。"""
    global _custom_cache
    target = ROMAJI_TABLE_PATH if path is None else path
    try:
        st = os.stat(target)
    except OSError:
        return _DEFAULT_TABLE, PREFIXES
    key = (target, st.st_mtime_ns, st.st_size)
    if _custom_cache and _custom_cache[0] == key:
        return _custom_cache[1], _custom_cache[2]
    try:
        with open(target, encoding="utf-8-sig") as f:
            table, prefixes = parse_romaji_tsv(f.read())
        _custom_cache = (key, table, prefixes)
        return table, prefixes
    except OSError:
        return _DEFAULT_TABLE, PREFIXES


def import_romaji_table(src_path, dst_path=None):
    """外部のローマ字表 TSV ファイルを検証して ROMAJI_TABLE_PATH に保存する。登録エントリ数を返す。"""
    with open(src_path, encoding="utf-8-sig") as f:
        text = f.read()
    table, _ = parse_romaji_tsv(text)
    if not table:
        raise ValueError("有効なローマ字の定義が見つかりませんでした。")
    dst = ROMAJI_TABLE_PATH if dst_path is None else dst_path
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, dst)
    return len(table)


def reset_romaji_table(dst_path=None):
    """カスタムローマ字表を削除して標準に戻す。"""
    global _custom_cache
    dst = ROMAJI_TABLE_PATH if dst_path is None else dst_path
    try:
        os.remove(dst)
    except OSError:
        pass
    _custom_cache = None


# かな → ローマ字(元のキー列が分からないときに F9・F10 で使う)。訓令式より、よく打つ綴りを優先する
TO_ROMAJI = {}
for _k, _v in sorted(ROMAJI.items(), key=lambda kv: (len(kv[0]), kv[0])):
    if _k[0] not in "xlqcw" or _k in ("wa", "wo", "wyi", "wye"):
        TO_ROMAJI.setdefault(_v, _k)
for _v, _k in (("し", "shi"), ("ち", "chi"), ("つ", "tsu"), ("ふ", "fu"), ("じ", "ji"), ("ん", "nn"),
               ("しゃ", "sha"), ("しゅ", "shu"), ("しょ", "sho"), ("ちゃ", "cha"), ("ちゅ", "chu"), ("ちょ", "cho"),
               ("じゃ", "ja"), ("じゅ", "ju"), ("じょ", "jo"), ("ふゅ", "fyu"), ("ゔ", "vu"),
               ("っ", "xtu"), ("ゃ", "xya"), ("ゅ", "xyu"), ("ょ", "xyo"),
               ("ぁ", "xa"), ("ぃ", "xi"), ("ぅ", "xu"), ("ぇ", "xe"), ("ぉ", "xo"), ("ゎ", "xwa"),
               ("ヵ", "xka"), ("ヶ", "xke"), ("ゕ", "xka"), ("ゖ", "xke")):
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


# 同じキーで打つ、形の近い記号 → 打ったときに入る記号
OTHER_SYMBOLS = {"¥": "￥", "￥": "￥", "〜": "～", "−": "ー", "“": "”", "‘": "’"}


def typed_symbol(c):
    """記号 1 つを、ローマ字入力で打ったときに入る形にする(( → （、. → 。、/ → ・)。記号でなければ None。"""
    if c.isspace() or not c.isprintable():
        return None
    if c in OTHER_SYMBOLS:
        return OTHER_SYMBOLS[c]
    n = unicodedata.normalize("NFKC", c)
    if len(n) == 1:
        c = ROMAJI.get(n, c if n.isascii() else n)
    return c if c == "ー" or unicodedata.category(c)[0] in "PS" else None


def reading_of(s):
    """ユーザー辞書の読みにできる形(ひらがなと記号)にする。カタカナはひらがなに、記号は打ったときに入る形に
    そろえる(「(」で登録しても、打って入る「（」で引けるように)。漢字や英数字が混ざっていれば None。"""
    out = []
    for c in to_hiragana(s):
        if not ("ぁ" <= c <= "ゖ" or c == "ー"):
            c = typed_symbol(c)
            if c is None:
                return None
        out.append(c)
    return "".join(out) or None


def is_symbols(s):
    """記号だけの読みか(ー だけも含む)。"""
    return bool(s) and not any("ぁ" <= c <= "ゖ" or c.isalnum() and c != "ー" for c in s)


class Romaji:
    """打ったローマ字をかなにする。未確定文字列内のカーソル移動・途中挿入・削除、句読点・文字幅設定、
    および F9・F10(英数に戻す)のための元のキー列保持に対応する。"""

    def __init__(self, settings=None, table_path=None):
        self._kana, self.pending = "", ""
        self._cursor = 0
        self.chunks = []  # [かな, 打ったキー列] の並び。つなげると _kana になる
        self.settings = settings
        self.table_path = table_path

    def _opt(self, key, default):
        if self.settings is None:
            return default
        val = self.settings[key]
        return default if val is None else val

    def _format_alpha(self, s):
        """かなにならない英字や打ちかけの pending を表示・確定する幅に整える。"""
        w = self._opt("alpha_width", "auto")
        if w == "half":
            return s
        if w == "full":
            return to_full(s)
        return full_letters(s)

    def _format_digit(self, ch):
        return ch.translate(FULL_DIGITS_TRANS) if self._opt("digit_width", "half") == "full" else ch

    def _resolve_mapped(self, seq, default_out):
        """句読点・中黒・括弧・波ダッシュ・記号幅の設定を反映した出力文字を返す。"""
        sym_half = self._opt("symbol_width", "full") == "half"
        if seq == ",":
            return PUNCT_CHARS.get(self._opt("punct_mode", "ten_maru"), ("、", "。"))[0]
        if seq == ".":
            return PUNCT_CHARS.get(self._opt("punct_mode", "ten_maru"), ("、", "。"))[1]
        if seq == "/":
            if self._opt("slash_mode", "nakaguro") == "slash":
                return "/" if sym_half else "／"
            return default_out
        if seq in ("[", "]"):
            if self._opt("bracket_mode", "kagi") == "square":
                return seq if sym_half else ("［" if seq == "[" else "］")
            return default_out
        if seq == "~":
            if sym_half:
                return "~"
            return "〜" if self._opt("wave_mode", "tilde") == "wave" else "～"
        if sym_half and len(seq) == 1 and seq in HALF_WIDTHABLE_SYMBOLS:
            return seq
        return default_out

    @property
    def kana(self):
        return self._kana

    @kana.setter
    def kana(self, value):
        if value != self._kana:
            self._kana, self.chunks = value, []
        self._cursor = len(self._kana)

    @property
    def cursor(self):
        return self._cursor

    @cursor.setter
    def cursor(self, value):
        self.flush_pending()
        self._cursor = max(0, min(len(self._kana), int(value)))

    def caret(self):
        """text() の中でのカーソル位置(0 〜 len(text()))。"""
        return self._cursor + len(self._format_alpha(self.pending))

    def at_end(self):
        return self._cursor == len(self._kana)

    def _ensure_chunks(self):
        if "".join(k for k, _ in self.chunks) != self._kana:
            self.chunks = [[c, kana_to_romaji(c)] for c in self._kana]

    def _split_chunk_at(self, pos):
        """_kana の文字位置 pos が chunks の要素境界になるように必要なら分割し、その要素インデックスを返す。"""
        self._ensure_chunks()
        if pos <= 0:
            return 0
        at = 0
        for idx, (k, _r) in enumerate(self.chunks):
            if at == pos:
                return idx
            end = at + len(k)
            if pos < end:
                expanded = [[c, kana_to_romaji(c)] for c in k]
                self.chunks[idx:idx + 1] = expanded
                return idx + (pos - at)
            at = end
        return len(self.chunks)

    def _insert(self, kana, raw):
        if not kana:
            return
        if self._cursor == len(self._kana):
            if "".join(k for k, _ in self.chunks) != self._kana:
                self.chunks = [[self._kana, kana_to_romaji(self._kana)]] if self._kana else []
            self._kana += kana
            self.chunks.append([kana, raw])
            self._cursor = len(self._kana)
            return
        idx = self._split_chunk_at(self._cursor)
        self.chunks.insert(idx, [kana, raw])
        self._kana = self._kana[:self._cursor] + kana + self._kana[self._cursor:]
        self._cursor += len(kana)

    def _char_before_cursor(self):
        return self._kana[self._cursor - 1:self._cursor] if self._cursor > 0 else ""

    def _reclaim_dead_consonants(self, ch, table, prefixes):
        """打ち損じて全角英字のまま確定前に入った子音列(例: cytto → ｃｙっと で っと を消した直後の ｃｙ)に
        母音や後続子音 ch を打ち直したとき、pending に戻してかなとして補完する(ｃｙ + o → ちょ)。"""
        if self.pending or self._cursor <= 0 or not (len(ch) == 1 and ch.isascii() and ch.isalpha() and ch.islower()):
            return
        prev = self._char_before_cursor()
        if not (("a" <= prev <= "z") or ("ａ" <= prev <= "ｚ")):
            return
        idx = self._split_chunk_at(self._cursor)
        for m in (2, 1):
            if idx < m:
                continue
            span = self.chunks[idx - m:idx]
            if not all(len(r) == 1 and r.isascii() and r.isalpha() and r.islower() and r not in "aiueon"
                       and k == self._format_alpha(r) for k, r in span):
                continue
            if idx - m > 0:
                prev_k = self.chunks[idx - m - 1][0]
                if any((c.isascii() and c.isalpha()) or ("Ａ" <= c <= "Ｚ") or ("ａ" <= c <= "ｚ") for c in prev_k):
                    continue
            cand = "".join(r for _, r in span) + ch
            if cand in table or cand in prefixes:
                del_len = sum(len(k) for k, _ in span)
                del self.chunks[idx - m:idx]
                self._kana = self._kana[:self._cursor - del_len] + self._kana[self._cursor:]
                self._cursor -= del_len
                self.pending = cand[:-1]
                return

    def feed(self, ch):
        prev = self._char_before_cursor()
        if not self.pending and ch in AFTER_DIGIT and prev.isascii() and prev.isdigit():
            self._insert(ch, ch)
            return
        if not self.pending and len(ch) == 1 and ch.isascii() and ch.isdigit():
            self._insert(self._format_digit(ch), ch)
            return
        table, prefixes = active_romaji_table(self.table_path)
        self._reclaim_dead_consonants(ch, table, prefixes)
        self.pending += ch
        steps = 0
        while self.pending and steps < 32:
            steps += 1
            p = self.pending
            if len(p) == 1 and p.isascii() and p.isdigit() and p not in table and p not in prefixes:
                self._insert(self._format_digit(p), p)
                self.pending = ""
                return
            if p in table and p not in prefixes:
                out, nxt = table[p]
                self._insert(self._resolve_mapped(p, out), p[:len(p) - len(nxt)] or p)
                self.pending = nxt
            elif p in prefixes or p in table:  # まだ続きがありうる("n" など)
                return
            elif len(p) >= 2 and p[0] == p[1] and p[0].isalpha() and p[0].lower() not in "aiueon":
                self._insert("っ", p[0])
                self.pending = p[1:]
            elif p[0] == "n":
                self._insert("ん", "n")
                self.pending = p[1:]
            elif p[:-1] in table:
                out, nxt = table[p[:-1]]
                self._insert(self._resolve_mapped(p[:-1], out), p[:-1])
                self.pending = nxt + p[-1]
            else:
                c0 = p[0]
                if c0.isascii() and c0.isdigit():
                    self._insert(self._format_digit(c0), c0)
                else:
                    self._insert(self._format_alpha(c0), c0)
                self.pending = p[1:]

    def flush_pending(self):
        if self.pending:
            p, self.pending = self.pending, ""
            self._insert("ん" if p == "n" else self._format_alpha(p), p)

    def flush(self):
        self.flush_pending()
        self._cursor = len(self._kana)
        return self.kana

    def left(self):
        """未確定カーソルを 1 文字左へ動かす。動いたら True。"""
        had_pending = bool(self.pending)
        self.flush_pending()
        if self._cursor > 0:
            self._cursor -= 1
            return True
        return had_pending

    def right(self):
        """未確定カーソルを 1 文字右へ動かす。動いたら True。"""
        had_pending = bool(self.pending)
        self.flush_pending()
        if self._cursor < len(self._kana):
            self._cursor += 1
            return True
        return had_pending

    def home(self):
        """未確定カーソルを先頭へ動かす。"""
        had_pending = bool(self.pending)
        self.flush_pending()
        changed = self._cursor != 0 or had_pending
        self._cursor = 0
        return changed

    def end(self):
        """未確定カーソルを末尾へ動かす。"""
        had_pending = bool(self.pending)
        self.flush_pending()
        changed = self._cursor != len(self._kana) or had_pending
        self._cursor = len(self._kana)
        return changed

    def backspace(self):
        if self.pending:
            self.pending = self.pending[:-1]
            return True
        if not self._kana or self._cursor <= 0:
            return False
        if self._cursor == len(self._kana):
            if "".join(k for k, _ in self.chunks) == self._kana and self.chunks:
                k, _ = self.chunks[-1]
                if len(k) > 1:  # しゃ の ゃ だけ消した: 残りの し は ローマ字に戻して覚え直す
                    self.chunks[-1] = [k[:-1], kana_to_romaji(k[:-1])]
                else:
                    self.chunks.pop()
                self._kana = self._kana[:-1]
                self._cursor = len(self._kana)
            else:
                self.kana = self._kana[:-1]
            return True
        i0 = self._split_chunk_at(self._cursor - 1)
        i1 = self._split_chunk_at(self._cursor)
        del self.chunks[i0:i1]
        self._kana = self._kana[:self._cursor - 1] + self._kana[self._cursor:]
        self._cursor -= 1
        return True

    def delete(self):
        """カーソルの右 1 文字を消す(Delete キー / Ctrl+D)。消したら True。"""
        if self.pending:
            self.flush_pending()
        if self._cursor >= len(self._kana):
            return False
        i0 = self._split_chunk_at(self._cursor)
        i1 = self._split_chunk_at(self._cursor + 1)
        del self.chunks[i0:i1]
        self._kana = self._kana[:self._cursor] + self._kana[self._cursor + 1:]
        return True

    def add_kana(self, k):
        """かな入力のかなを 1 つ足す。濁点・半濁点のキーはカーソル直前の字に付ける(か + ゛ → が)。"""
        self.flush_pending()
        prev = self._char_before_cursor()
        mark = combine(prev, k) if k in "゛゜" else None
        if mark:
            self.backspace()
            self._insert(mark, kana_to_romaji(mark))
        else:
            self._insert(k, kana_to_romaji(k))

    def add_letter(self, ch):
        """英字やテンキー等の文字をそのまま足す(alpha_width='full' のときだけ英字を全角化)。"""
        self.flush_pending()
        out = to_full(ch) if (self._opt("alpha_width", "auto") == "full" and ch.isascii() and ch.isalpha()) else ch
        self._insert(out, ch)

    def raw(self, start=0, end=None):
        """読みの start〜end 文字目を打ったときのキー列(半角)。分からないところはかなから戻す。"""
        p_disp = self._format_alpha(self.pending)
        disp = self._kana[:self._cursor] + p_disp + self._kana[self._cursor:]
        end = len(disp) if end is None else end
        if "".join(k for k, _ in self.chunks) == self._kana:
            if self.pending:
                idx = self._split_chunk_at(self._cursor)
                chunks = self.chunks[:idx] + [[p_disp, self.pending]] + self.chunks[idx:]
            else:
                chunks = self.chunks
        else:
            chunks = []
        out, at = [], 0
        for k, r in chunks:
            a, b = max(start, at), min(end, at + len(k))
            if a < b:
                out.append(r if (a, b) == (at, at + len(k)) else kana_to_romaji(k[a - at:b - at]))
            at += len(k)
        if not chunks and start < len(disp):
            out.insert(0, kana_to_romaji(disp[start:min(end, len(disp))]))
        return "".join(out)

    def text(self):
        """入力中の表示。打ちかけのローマ字もカーソル位置に挟んで見せる。"""
        p_disp = self._format_alpha(self.pending)
        if self._cursor == len(self._kana):
            return self._kana + p_disp
        return self._kana[:self._cursor] + p_disp + self._kana[self._cursor:]

    def empty(self):
        return not self._kana and not self.pending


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


def _romaji_run_to_kana(run, flush=False):
    r = Romaji()
    for ch in run.lower():
        r.feed(ch)
    if flush:
        r.flush()
    kana = "".join(chr(ord(c) - 0xFEE0) if "\uff41" <= c <= "\uff5a" else c for c in r.kana)
    return kana + r.pending


def convert_reading_romaji(text, cursor=None, flush=False):
    """ユーザー辞書の「読み」欄用: カーソル直前の半角ローマ字列をリアルタイムでひらがなへ変換する。
    ExnerIME.exe 自身の窓では再入防止のため TSF を無効化しているので、欄側で直接ローマ字→かな変換を行う。"""
    if flush and cursor is None:
        out, i, n = [], 0, len(text)
        while i < n:
            if ("a" <= text[i].lower() <= "z") or text[i] == "-":
                j = i + 1
                while j < n and (("a" <= text[j].lower() <= "z") or text[j] == "-"):
                    j += 1
                out.append(_romaji_run_to_kana(text[i:j], flush=True))
                i = j
            else:
                out.append(text[i])
                i += 1
        res = "".join(out)
        return res, len(res)
    if cursor is None:
        cursor = len(text)
    cursor = max(0, min(len(text), cursor))
    i = cursor
    while i > 0 and (("a" <= text[i - 1].lower() <= "z") or text[i - 1] == "-"):
        i -= 1
    if i == cursor:
        return text, cursor
    replaced = _romaji_run_to_kana(text[i:cursor], flush=flush)
    return text[:i] + replaced + text[cursor:], i + len(replaced)

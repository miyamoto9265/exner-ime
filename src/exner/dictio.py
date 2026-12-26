"""ユーザー辞書の読み込みと書き出し(ほかの IME のテキスト形式)。

読み込めるのは「読み<TAB>語<TAB>品詞[<TAB>コメント]」の 1 行 1 語のテキスト:
  - Google 日本語入力(Mozc)の書き出し: UTF-8、# で始まる行は注記
  - Microsoft IME の「一覧の出力」: UTF-16(BOM つき)か Shift_JIS、! で始まる行は注記
  - ATOK・Gboard の書き出しも同じ形なので読める
文字コードは BOM、UTF-16 の 0 バイト、UTF-8 として読めるか、の順に見て、どれでもなければ Shift_JIS(cp932)。

書き出しは Microsoft IME の形(UTF-16 BOM つき、先頭に「!Microsoft IME Dictionary Tool」、改行 CRLF)。
Microsoft IME はそのまま、Google 日本語入力も先頭の行で Microsoft IME の形と見分けて読み込める。
"""
import time

from .romaji import reading_of

MAX_BYTES = 32 * 1024 * 1024
MAX_WORD = 64       # 語の長さの上限(文字)
MAX_READING = 64

# UI で選べる品詞一覧
POS_CHOICES = (
    "名詞", "固有名詞", "人名", "地名", "短縮よみ",
    "サ変名詞", "五段動詞", "一段動詞", "形容詞", "顔文字", "抑制単語",
)

# 変換の候補にしない品詞: サジェストのみ(予測入力だけの登録)。抑制単語(その語を出さないための登録)は有効に取り込む
SKIP_POS = {"サジェストのみ"}

# 外部 IME の品詞名 → Exner 内部の正規化品詞名
NORMALIZE_POS = {
    "名詞": "名詞",
    "固有名詞": "固有名詞",
    "人名": "人名", "姓": "人名", "名": "人名",
    "地名": "地名その他", "地名その他": "地名その他",
    "短縮よみ": "短縮よみ",
    "名詞サ変": "サ変名詞", "サ変名詞": "サ変名詞", "サ変": "サ変名詞",
    "一段動詞": "一段動詞", "動詞一段": "一段動詞", "上一段": "一段動詞", "下一段": "一段動詞",
    "五段動詞": "五段動詞",
    "形容詞": "形容詞",
    "顔文字": "顔文字",
    "抑制単語": "抑制単語",
}

# 書き出しで残す品詞(Google 日本語入力と Microsoft IME のどちらも読める名前)。ほかは「名詞」にする
EXPORT_POS = {
    "名詞": "名詞", "固有名詞": "固有名詞", "人名": "人名",
    "地名": "地名その他", "地名その他": "地名その他",
    "短縮よみ": "短縮よみ", "サ変名詞": "名詞サ変",
    "五段動詞": "動詞五段", "一段動詞": "一段動詞", "形容詞": "形容詞",
    "顔文字": "顔文字", "抑制単語": "抑制単語",
}
KEEP_POS = set(EXPORT_POS) - {"名詞"}


def normalize_pos(pos):
    if not pos:
        return ""
    if pos in NORMALIZE_POS:
        return NORMALIZE_POS[pos]
    if "五段" in pos:
        return "五段動詞"
    if "一段" in pos:
        return "一段動詞"
    if "サ変" in pos:
        return "サ変名詞"
    if "人名" in pos:
        return "人名"
    if "地名" in pos:
        return "地名その他"
    return pos


class ImportResult:
    def __init__(self):
        self.added = 0       # 新しく入れた語
        self.existing = 0    # 登録済み(ファイルの中の重なりを含む)
        self.skipped = 0     # 読みに使えない文字がある・サジェストのみなど
        self.broken = 0      # 読めなかった行(列が足りない・空の欄)

    def message(self):
        parts = [f"{self.added} 語を読み込みました。"]
        if self.existing:
            parts.append(f"{self.existing} 語は登録済みのため飛ばしました。")
        if self.skipped:
            parts.append(f"{self.skipped} 語は読みにひらがなと記号以外の文字があるか、"
                         "サジェストのみなどの登録のため飛ばしました。")
        if self.broken:
            parts.append(f"{self.broken} 行は形が合わないため飛ばしました。")
        return "\n".join(parts)


class DictFormatError(ValueError):
    pass


def decode(raw):
    """バイト列を文字列に。BOM → UTF-16 の 0 バイト → UTF-8 → Shift_JIS の順に試す。"""
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    head = raw[:2048]
    if b"\x00" in head:  # BOM のない UTF-16(UTF-8・Shift_JIS の文字には 0 バイトが無い。改行やタブの上位が 0)
        odd = head[1::2].count(b"\x00")
        even = head[0::2].count(b"\x00")
        return raw.decode("utf-16-le" if odd >= even else "utf-16-be")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("cp932")
    except UnicodeDecodeError:
        raise DictFormatError("文字コードが分かりませんでした。") from None


BAD_READING = "読みはひらがなか記号で入れてください。"


def to_reading(s):
    """登録する読みにする(romaji.reading_of)。読みに使えない文字があるか、長すぎれば None。"""
    r = reading_of(s.strip())
    return r if r and len(r) <= MAX_READING else None


def parse(text):
    """[(読み, 語, 品詞)] と ImportResult(broken・skipped を数えたもの)。"""
    res = ImportResult()
    out = []
    for line in text.splitlines():
        line = line.rstrip("\r\n")
        if not line.strip() or line[0] in "!#":
            continue
        cols = line.split("\t")
        if len(cols) < 2:
            res.broken += 1
            continue
        reading, word = cols[0].strip(), cols[1].strip()
        raw_pos = cols[2].strip().rstrip("$*") if len(cols) > 2 else ""
        if not reading or not word or len(word) > MAX_WORD:
            res.broken += 1
            continue
        reading = to_reading(reading)
        if raw_pos in SKIP_POS or not reading:
            res.skipped += 1
            continue
        pos = normalize_pos(raw_pos)
        out.append((reading, word, pos))
    return out, res


def import_file(path, words):
    """ファイルの語を「手動登録」の語として words(UserWords)に入れる。登録済みの語は重ねない。"""
    with open(path, "rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise DictFormatError("ファイルが大きすぎます。")
    entries, res = parse(decode(raw))
    if not entries and not res.skipped and not res.broken:
        raise DictFormatError("登録できる語が見つかりませんでした。")
    added = words.add_many([(r, w, p if p in KEEP_POS else None) for r, w, p in entries])
    res.added = added
    res.existing = len(entries) - added
    return res


def _export_godan_pos(reading, word, pos):
    if pos == "五段動詞" and reading:
        row_map = {"う": "動詞ワ行五段", "く": "動詞カ行五段", "ぐ": "動詞ガ行五段", "す": "動詞サ行五段",
                   "つ": "動詞タ行五段", "ぬ": "動詞ナ行五段", "ぶ": "動詞バ行五段", "む": "動詞マ行五段",
                   "る": "動詞ラ行五段"}
        return row_map.get(reading[-1], "名詞")
    return EXPORT_POS.get(pos or "名詞", "名詞")


def export_text(words):
    lines = ["!Microsoft IME Dictionary Tool", "!Version:", "!Format:WORDLIST",
             "!User Dictionary Name: Exner IME", "!DateTime: " + time.strftime("%Y/%m/%d %H:%M:%S"), ""]
    for r, w, info in sorted(words.items(), key=lambda t: (t[0], t[1])):
        if "\t" in w or "\n" in w or "\r" in w:
            continue
        lines.append(f"{r}\t{w}\t{_export_godan_pos(r, w, info.get('pos'))}")
    return "\r\n" .join(lines) + "\r\n"


def export_file(path, words):
    """Microsoft IME と Google 日本語入力が読める形で書き出す。書き出した語の数を返す。"""
    text = export_text(words)
    with open(path, "wb") as f:
        f.write(b"\xff\xfe" + text.encode("utf-16-le"))
    return sum(1 for ln in text.split("\r\n") if ln and not ln.startswith("!"))

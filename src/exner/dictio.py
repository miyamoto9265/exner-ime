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

# 変換の候補にしない品詞: 抑制単語(その語を出さないための登録)、サジェストのみ(予測入力だけの登録)
SKIP_POS = {"抑制単語", "サジェストのみ"}
# 書き出しで残す品詞(Google 日本語入力と Microsoft IME のどちらも読める名前)。ほかは「名詞」にする
EXPORT_POS = {"名詞": "名詞", "固有名詞": "固有名詞", "人名": "人名", "地名": "地名その他", "地名その他": "地名その他",
              "短縮よみ": "短縮よみ", "顔文字": "顔文字"}
KEEP_POS = set(EXPORT_POS) - {"名詞"}  # 読み込んだ語に覚えておく品詞


class ImportResult:
    def __init__(self):
        self.added = 0       # 新しく入れた語
        self.existing = 0    # 登録済み(ファイルの中の重なりを含む)
        self.skipped = 0     # 読みに使えない文字がある・抑制単語など
        self.broken = 0      # 読めなかった行(列が足りない・空の欄)

    def message(self):
        parts = [f"{self.added} 語を読み込みました。"]
        if self.existing:
            parts.append(f"{self.existing} 語は登録済みのため飛ばしました。")
        if self.skipped:
            parts.append(f"{self.skipped} 語は読みにひらがなと記号以外の文字があるか、"
                         "抑制単語などの登録のため飛ばしました。")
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
        pos = cols[2].strip().rstrip("$*") if len(cols) > 2 else ""
        if not reading or not word or len(word) > MAX_WORD:
            res.broken += 1
            continue
        reading = to_reading(reading)
        if pos in SKIP_POS or not reading:
            res.skipped += 1
            continue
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


def export_text(words):
    lines = ["!Microsoft IME Dictionary Tool", "!Version:", "!Format:WORDLIST",
             "!User Dictionary Name: Exner IME", "!DateTime: " + time.strftime("%Y/%m/%d %H:%M:%S"), ""]
    for r, w, info in sorted(words.items(), key=lambda t: (t[0], t[1])):
        if "\t" in w or "\n" in w or "\r" in w:
            continue
        lines.append(f"{r}\t{w}\t{EXPORT_POS.get(info.get('pos') or '名詞', '名詞')}")
    return "\r\n".join(lines) + "\r\n"


def export_file(path, words):
    """Microsoft IME と Google 日本語入力が読める形で書き出す。書き出した語の数を返す。"""
    text = export_text(words)
    with open(path, "wb") as f:
        f.write(b"\xff\xfe" + text.encode("utf-16-le"))
    return sum(1 for ln in text.split("\r\n") if ln and not ln.startswith("!"))

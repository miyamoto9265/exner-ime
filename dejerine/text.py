"""文字列の処理: 正規化、文の区切り、n-gram のハッシュ、MinHash。

重い処理は numpy で文字コードの配列にしてまとめて計算する(1 文字ずつ Python で回すと 160 億字に耐えない)。
"""
import hashlib
import re
import unicodedata

import numpy as np

# --- 正規化 -----------------------------------------------------------------

# 制御文字と見えない文字。\t と \n は残す。ZWJ(U+200D)は絵文字の合成に使うので残す
CTRL = re.compile("[\x00-\x08\x0b-\x1f\x7f​‌‎‏  ⁠﻿]")
HEADING = re.compile(r"^#{1,6}[ \t]+")  # Uzushio 系の出典は見出しに Markdown の # が付く
BLANKS = re.compile(r"\n{3,}")


def normalize(text):
    """どの出典にも同じようにかける最小限の正規化。全角・半角は変えない(IME では表記の違いに意味がある)。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    text = CTRL.sub("", text)
    lines = [HEADING.sub("", line).rstrip() for line in text.split("\n")]
    return BLANKS.sub("\n\n", "\n".join(lines)).strip()


# --- 文字種 -----------------------------------------------------------------

def codepoints(text):
    return np.frombuffer(text.encode("utf-32-le"), dtype=np.uint32)


def char_stats(cp):
    """(ひらがなの割合, 日本語の文字の割合)。分母は空白以外の文字。"""
    space = (cp == 0x20) | (cp == 0x3000) | (cp == 0x0A) | (cp == 0x09)
    n = int((~space).sum())
    if n == 0:
        return 0.0, 0.0
    hira = (cp >= 0x3041) & (cp <= 0x309F)
    kata = ((cp >= 0x30A0) & (cp <= 0x30FF)) | ((cp >= 0x31F0) & (cp <= 0x31FF)) | ((cp >= 0xFF66) & (cp <= 0xFF9F))
    kanji = ((cp >= 0x4E00) & (cp <= 0x9FFF)) | ((cp >= 0x3400) & (cp <= 0x4DBF)) | ((cp >= 0x20000) & (cp <= 0x3FFFF)) \
        | ((cp >= 0xF900) & (cp <= 0xFAFF)) | (cp == 0x3005) | (cp == 0x3006) | (cp == 0x30F6)
    punct = (cp >= 0x3000) & (cp <= 0x303F)
    return float(hira.sum()) / n, float((hira | kata | kanji | punct).sum()) / n


# --- 文の区切り -------------------------------------------------------------

OPEN = "「『（(【［[〈《〔｛{“‘"
CLOSE = "」』）)】］]〉》〕｝}”’"
ENDS = set("。！？!?")


def sentence_spans(text, max_depth_chars=400):
    """文の (始め, 終わり) の列。かっこの中の「。」では切らない(「行く。」と言った → 1 文)。

    改行でも切る。かっこが閉じないまま max_depth_chars 字続いたら、閉じ忘れとみなして深さを戻す。
    文末記号の後ろに続く閉じかっこや文末記号(「。」」「！？」)は前の文に含める。
    文末記号で終わるかっこの直後に次のかっこが始まるとき(会話文が続くとき)は、そこで切る。
    """
    spans = []
    start = 0
    depth = 0
    opened_at = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            if i > start:
                spans.append((start, i))
            start = i + 1
            depth = 0
        elif ch in OPEN:
            if depth == 0:
                opened_at = i
            depth += 1
        elif ch in CLOSE:
            depth = max(0, depth - 1)
            # 会話文が続くとき(「本当？」「うん。」)は、閉じかっこの後ろで切る
            if depth == 0 and i > start and text[i - 1] in ENDS and i + 1 < n and text[i + 1] in OPEN:
                spans.append((start, i + 1))
                start = i + 1
        elif ch in ENDS and depth == 0:
            j = i + 1
            while j < n and (text[j] in ENDS or text[j] in CLOSE):
                j += 1
            spans.append((start, j))
            start = j
            i = j
            continue
        if depth and i - opened_at > max_depth_chars:
            depth = 0
        i += 1
    if start < n and text[start:].strip():
        spans.append((start, n))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def sentences(text):
    return [text[a:b].strip() for a, b in sentence_spans(text)]


# --- ハッシュ ---------------------------------------------------------------

M64 = np.uint64(0xFFFFFFFFFFFFFFFF)


def splitmix(x):
    """64 bit の値をよく混ぜる(splitmix64 の仕上げ)。x は uint64 の配列。"""
    with np.errstate(over="ignore"):
        x = x + np.uint64(0x9E3779B97F4A7C15)
        x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        return x ^ (x >> np.uint64(31))


def ngram_hashes(cp, n, mix=True):
    """文字コードの配列の、長さ n の並びすべてのハッシュ(uint64)。

    mix=False は多項式ハッシュのまま返す(一致を調べるだけならこれで足り、速い)。"""
    if len(cp) < n:
        return np.zeros(0, dtype=np.uint64)
    c = cp.astype(np.uint64)
    m = len(c) - n + 1
    h = np.zeros(m, dtype=np.uint64)
    with np.errstate(over="ignore"):
        for j in range(n):
            h = h * np.uint64(1000003) + c[j:j + m]
    return splitmix(h) if mix else h


def strip_space(text):
    return "".join(text.split())


def line_hash(line):
    return int.from_bytes(hashlib.blake2b(line.encode("utf-8"), digest_size=8).digest(), "little")


def stable_hash(text):
    return hashlib.blake2b(text.encode("utf-8"), digest_size=8).hexdigest()


# --- 評価データとの重なり ---------------------------------------------------

def _hits(h, banned):
    if not len(h) or not len(banned):
        return False
    idx = np.searchsorted(banned, h)
    idx[idx == len(banned)] = 0
    return bool((banned[idx] == h).any())


def contaminated(text, banned, n):
    """text の空白を除いた n 文字の並びが一つでも banned(ngram_hashes(mix=False) のソート済み)にあるか。"""
    return _hits(ngram_hashes(codepoints(strip_space(text)), n, mix=False), banned)


def drop_contaminated(text, banned, n):
    """評価データと重なる文を消した本文と、消した文の数。かっこ内の「。」で切らない区切りを使う。"""
    if not contaminated(text, banned, n):
        return text, 0
    out = []
    dropped = 0
    last = 0
    for a, b in sentence_spans(text):
        if contaminated(text[a:b], banned, n):
            out.append(text[last:a])
            last = b
            dropped += 1
    out.append(text[last:])
    return BLANKS.sub("\n\n", "".join(out)).strip(), dropped


# --- MinHash ----------------------------------------------------------------

class MinHasher:
    """文字 5-gram の MinHash を作り、LSH のバンドのハッシュにする。

    bands × rows = perms。16 × 8 だと、Jaccard 類似度 0.7 前後から同じバンドに入りやすくなる。
    長い文書は先頭 max_chars 字だけを見る(重複はたいてい先頭から分かる)。
    """

    def __init__(self, seed, shingle=5, bands=16, rows=8, max_chars=20_000):
        rng = np.random.default_rng(seed)
        self.seeds = rng.integers(0, 2**63, size=bands * rows, dtype=np.int64).astype(np.uint64)
        # 置換ごとのハッシュは「混ぜた値 xor 種」に奇数を掛けるだけにする(splitmix を置換の数だけ回すより速い)
        self.mults = rng.integers(0, 2**63, size=bands * rows, dtype=np.int64).astype(np.uint64) * np.uint64(2) + np.uint64(1)
        self.shingle, self.bands, self.rows, self.max_chars = shingle, bands, rows, max_chars

    def bands_of(self, text):
        cp = codepoints(strip_space(text[: self.max_chars]))
        h = ngram_hashes(cp, self.shingle)
        if not len(h):
            h = splitmix(cp.astype(np.uint64)) if len(cp) else np.zeros(1, dtype=np.uint64)
        h = np.unique(h)
        with np.errstate(over="ignore"):
            sig = ((h[:, None] ^ self.seeds[None, :]) * self.mults[None, :]).min(axis=0)
        sig = sig.reshape(self.bands, self.rows)
        b = sig[:, 0].copy()
        for r in range(1, self.rows):
            b = splitmix(b ^ sig[:, r])
        return b

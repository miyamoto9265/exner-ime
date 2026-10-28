"""2つの表記が「同じ語の書き方の違い(表記ゆれ)」かどうかを見分ける。評価で、表記ゆれを外れに数えないために使う。

表記ゆれとみなすのは、次のどちらか:
  - ひらがなに直すと同じ(ココ／ここ)
  - UniDic の語彙素の並びが同じで、一方の漢字がもう一方の漢字の一部(みて／見て、ほうに／方に、しかた／仕方)
漢字が入れ替わるもの(超える／越える、早い／速い、溜まる／貯まる)は、語彙素が同じでも別の語として扱う。
同訓異字こそ見分けたいため。そのぶん異体字(註文／注文)も別の語に数えるが、数は少ない。
必要: mecab、unidic-lite (requirements-dev.txt)
"""
import functools
import re

import MeCab
import unidic_lite

_tagger = MeCab.Tagger("-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r nul")
_KANJI = re.compile(r"[一-龯々〆ヶ]")
LEMMA_FIELD = 7


def _hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


@functools.lru_cache(maxsize=200_000)
def _lemmas(s):
    out, node = [], _tagger.parseToNode(s)
    while node:
        if node.surface:
            f = node.feature.split(",")
            out.append(f[LEMMA_FIELD] if len(f) > LEMMA_FIELD and f[LEMMA_FIELD] not in ("", "*") else node.surface)
        node = node.next
    return tuple(out)


def _subsequence(short, long):
    it = iter(long)
    return all(c in it for c in short)


def same_word(a, b):
    if a == b or _hiragana(a) == _hiragana(b):
        return True
    if _lemmas(a) != _lemmas(b):
        return False
    ka, kb = "".join(_KANJI.findall(a)), "".join(_KANJI.findall(b))
    return _subsequence(ka, kb) or _subsequence(kb, ka)

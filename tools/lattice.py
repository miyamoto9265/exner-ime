"""読みの文から、Mozc の辞書で引ける語をすべて並べたラティス(候補の網)を作る。

辺は (読みの開始位置, 終了位置, 表記, Mozc の語のコスト)。位置は読みの文字単位。
同じ区間・同じ表記の辺は、コストのいちばん小さいものだけ残す。辞書にない部分を通れるように、
1文字をそのまま(ひらがな)とカタカナにする辺も必ず入れる(コストは FALLBACK_COST)。
"""
import os
import sys

import MeCab

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner import converter  # noqa: E402

FALLBACK_COST = 20000


def to_katakana(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


class LatticeBuilder:
    def __init__(self):
        d = converter._dict_dir()
        self.tagger = MeCab.Tagger("-d " + d.replace("\\", "\\\\") + " -r " + os.devnull)

    def build(self, reading):
        """[(開始, 終了, 表記, コスト)]。開始・終了の順に並べる。"""
        lat = MeCab.Lattice()
        lat.set_sentence(reading)
        lat.set_request_type(MeCab.MECAB_ALL_MORPHS)
        self.tagger.parse(lat)
        # MeCab の位置はバイト単位なので、文字単位に直す
        byte_to_char, b = {}, 0
        for i, ch in enumerate(reading):
            byte_to_char[b] = i
            b += len(ch.encode("utf-8"))
        byte_to_char[b] = len(reading)
        best = {}
        for pos in range(b + 1):
            node = lat.begin_nodes(pos)
            while node:
                if node.surface and node.stat in (MeCab.MECAB_NOR_NODE, MeCab.MECAB_UNK_NODE):
                    start = byte_to_char.get(pos)
                    end = byte_to_char.get(pos + node.length)
                    # 辞書にない語(記号など)は、属性の欄ではなく入力の文字をそのまま表記にする
                    word = node.surface if node.stat == MeCab.MECAB_UNK_NODE else node.feature
                    if start is not None and end is not None and word:
                        key = (start, end, word)
                        if key not in best or node.wcost < best[key]:
                            best[key] = node.wcost
                node = node.bnext
        for i, ch in enumerate(reading):
            for w in {ch, to_katakana(ch)}:
                best.setdefault((i, i + 1, w), FALLBACK_COST)
        return sorted((s, e, w, c) for (s, e, w), c in best.items())


KANJI_DIGIT = {c: i for i, c in enumerate("〇一二三四五六七八九")}
KANJI_UNIT = {"十": 10, "百": 100, "千": 1000}
KANJI_BIG = {"万": 10 ** 4, "億": 10 ** 8, "兆": 10 ** 12}
FULL_WIDTH = str.maketrans("0123456789", "０１２３４５６７８９")


def kanji_value(s):
    """漢数字の文字列を算用数字の文字列に。位の字が無ければ 1 字ずつ読む(「一九八」→ 198)。"""
    if not any(c in KANJI_UNIT or c in KANJI_BIG for c in s):
        return "".join(str(KANJI_DIGIT[c]) for c in s)
    total = part = cur = 0
    for c in s:
        if c in KANJI_DIGIT:
            cur = cur * 10 + KANJI_DIGIT[c]
        elif c in KANJI_UNIT:
            part += (cur or 1) * KANJI_UNIT[c]
            cur = 0
        else:
            total += (part + cur or 1) * KANJI_BIG[c]
            part = cur = 0
    return str(total + part + cur)


def add_number_edges(edges):
    """漢数字の辺をつないだ区間に、算用数字(半角・全角)の辺を足す。Mozc の辞書の語には算用数字の表記が少ないので。"""
    numeral = set(KANJI_DIGIT) | set(KANJI_UNIT) | set(KANJI_BIG)
    by_start = {}
    for s, e, w, _ in edges:
        if numeral.issuperset(w):
            by_start.setdefault(s, []).append((e, w))
    spans = set()
    for start in by_start:
        stack = [(start, "")]
        seen = set()
        while stack:
            pos, text = stack.pop()
            for e, w in by_start.get(pos, ()):
                key = (e, text + w)
                if key not in seen and len(key[1]) <= 12:
                    seen.add(key)
                    spans.add((start, e, key[1]))
                    stack.append(key)
    have = {(s, e, w) for s, e, w, _ in edges}
    out = list(edges)
    for s, e, text in spans:
        v = kanji_value(text)
        for w in (v, v.translate(FULL_WIDTH)):
            if (s, e, w) not in have:
                have.add((s, e, w))
                out.append((s, e, w, FALLBACK_COST))
    return sorted(out)


def gold_dag(edges, n, gold):
    """表記をつなぐと gold になる道筋をすべてまとめた網。無ければ None。
    状態は (読みの位置, 表記の位置) で、(0, 0) から (n, len(gold)) まで。
    返り値は (状態の読みの位置のリスト, [(辺の番号, 元の状態, 先の状態)])。状態の番号は読みの位置の順。"""
    by_start = {}
    for k, (s, e, w, _) in enumerate(edges):
        by_start.setdefault(s, []).append(k)
    goal = (n, len(gold))
    trans, reach = [], {(0, 0)}
    # 読みの位置は辺を通るたびに増えるので、読みの位置の順に広げれば十分
    for rpos in range(n + 1):
        for state in sorted(x for x in reach if x[0] == rpos):
            for k in by_start.get(rpos, ()):
                s, e, w, _ = edges[k]
                if gold.startswith(w, state[1]):
                    t = (e, state[1] + len(w))
                    reach.add(t)
                    trans.append((k, state, t))
    if goal not in reach:
        return None
    # 終点にたどり着ける状態だけを残す
    alive, changed = {goal}, True
    back = {}
    for k, a, b in trans:
        back.setdefault(b, []).append(a)
    stack = [goal]
    while stack:
        for a in back.get(stack.pop(), ()):
            if a not in alive:
                alive.add(a)
                stack.append(a)
    states = sorted(alive)
    sid = {s: i for i, s in enumerate(states)}
    return [s[0] for s in states], [(k, sid[a], sid[b]) for k, a, b in trans if a in alive and b in alive]


def gold_path(edges, n, gold):
    """表記をつなぐと gold になる道筋のうち、辺の数がいちばん少ないもの(辺の番号の列)。無ければ None。"""
    by_start = {}
    for k, (s, e, w, _) in enumerate(edges):
        by_start.setdefault(s, []).append(k)
    # 状態は (読みの位置, 表記の位置)。辺の数が少ない道を幅優先で探す
    frontier, prev = [(0, 0)], {(0, 0): None}
    while frontier:
        nxt = []
        for state in frontier:
            rpos, spos = state
            if state == (n, len(gold)):
                path = []
                while prev[state] is not None:
                    state, k = prev[state]
                    path.append(k)
                return path[::-1]
            for k in by_start.get(rpos, ()):
                s, e, w, _ = edges[k]
                if gold.startswith(w, spos):
                    t = (e, spos + len(w))
                    if t not in prev:
                        prev[t] = (state, k)
                        nxt.append(t)
        frontier = nxt
    return None

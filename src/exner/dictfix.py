"""Mozc の辞書の直し(assets/dict_fixes.json)。

  add: 辞書に無い語を足す(例: はい → 牌、こうじ → 高次)。変換の網と、AI を使わないときの候補の両方に入れる
  block: 出さない表記(例: 「行なって」のような、表記の方針で使わないと決めた送りがな)。読みの頭と表記の頭で指す
"""
import functools
import json
import logging

from .config import resource_path

log = logging.getLogger(__name__)

DEFAULT_COST = 5000  # 足した語の区間に辞書の語が無いときの Mozc のコスト(ふつうの語くらい)


@functools.lru_cache(maxsize=1)
def data():
    try:
        with open(resource_path("assets", "dict_fixes.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        log.exception("could not load dict_fixes.json")
        d = {}
    add = {r: list(ws) for r, ws in d.get("add", {}).items()}
    block = [tuple(x) for x in d.get("block", ())]
    return add, block


def blocked(reading, word):
    """この読み(の区間)にこの表記を出さないか。"""
    _, block = data()
    return any(reading.startswith(r) and word.startswith(w) for r, w in block)


def added(reading):
    """この読みにぴったり合う、足した語。"""
    return data()[0].get(reading, [])


def fix_edges(reading, edges):
    """網の辺 [(開始, 終了, 表記, コスト)] を直す: 出さない表記を除き、足した語を入れる。
    足した語のコストは、同じ区間のいちばん安い語と同じにする(コストで有利にも不利にもせず、文脈で選ばせる)。"""
    from .lattice import FALLBACK_COST
    out = [x for x in edges if not blocked(reading[x[0]:x[1]], x[2])]
    add, _ = data()
    if not add:
        return out
    have = {(s, e, w) for s, e, w, _ in out}
    span_cost = {}
    for s, e, _, c in out:
        if c < FALLBACK_COST:
            span_cost[(s, e)] = min(c, span_cost.get((s, e), c))
    for r, ws in add.items():
        at = reading.find(r)
        while at >= 0:
            for w in ws:
                key = (at, at + len(r), w)
                if key not in have:
                    have.add(key)
                    out.append(key + (span_cost.get(key[:2], DEFAULT_COST),))
            at = reading.find(r, at + 1)
    return sorted(out)


def fix_candidates(reading, cands):
    """1 つの文節の候補(よく使う順)を直す。足した語は後ろに足す(AI を使わないときの並び。
    AI を使うときは網に入るので、文脈が合えば前に出る)。"""
    out = [c for c in cands if not blocked(reading, c)] or list(cands)
    out += [w for w in added(reading) if w not in out]
    return out

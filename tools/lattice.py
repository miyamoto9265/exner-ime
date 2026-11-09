"""ラティス(候補の網)と、学習用の正解の網。ラティスを作る部分は本体の src/exner/lattice.py にある。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from exner.lattice import (FALLBACK_COST, FULL_WIDTH, KANJI_BIG, KANJI_DIGIT, KANJI_UNIT,  # noqa: E402,F401
                           LatticeBuilder, add_number_edges, kanji_value, to_katakana)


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

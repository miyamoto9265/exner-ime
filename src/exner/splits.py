"""区切り替え: 今の文節の区切りの近くで、別の区切りの案を作り、良さそうな順に並べる。

案は、今の区切りから 1 か所だけ変えたもの(区切りを 1 つ消して 2 つの文節をつなぐ・区切りを 1〜2 字ずらす・
文節を 2 つに割る)。各案の点数は文節ごとの 1 位の点数の合計で、変換が今の表示と変わらない案は出さない。
点数の付け方は呼ぶ側が渡す(Exner LM の網の点数か、Mozc のコスト)。
"""

from .converter import FUNCTION_WORDS, is_kana

MAX_ALTERNATIVES = 4
NO_START = set("ぁぃぅぇぉゃゅょゎっんー")  # 文節の頭に来ない文字。「き｜ょう」のような区切りは出さない


def to_bounds(cuts, n):
    """区切りの位置(文節の境目) → [(開始, 終了)]。"""
    edges = [0, *cuts, n]
    return [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)]


def neighbors(bounds, n):
    """今の区切り bounds から 1 か所だけ変えた区切りの案。"""
    cuts = [b for _, b in bounds[:-1]]
    out = set()
    for i, c in enumerate(cuts):
        out.add(tuple(cuts[:i] + cuts[i + 1:]))  # 区切りを消す(前後の文節をつなぐ)
        lo = cuts[i - 1] if i else 0
        hi = cuts[i + 1] if i + 1 < len(cuts) else n
        for d in (-2, -1, 1, 2):  # 区切りをずらす
            if lo < c + d < hi:
                out.add(tuple(cuts[:i] + [c + d] + cuts[i + 1:]))
    for a, b in bounds:  # 文節を 2 つに割る
        for c in range(a + 1, b):
            out.add(tuple(sorted(cuts + [c])))
    out.discard(tuple(cuts))
    return [to_bounds(list(c), n) for c in sorted(out)]


def alternatives(reading, bounds, shown, best, k=MAX_ALTERNATIVES):
    """別の区切りの案を良い順に k 個まで [(文節の読みのリスト, 文節の表記のリスト)]。
    bounds: 今の区切り [(開始, 終了)]。shown: 今の表示(これと同じ変換になる案は出さない)。
    best(a, b): 読みの区間 [a, b) を 1 文節として変換した 1 位 (点数, 表記)。点数は大きいほど良い。無理なら None。"""
    memo = {}

    def best_of(a, b):
        if (a, b) not in memo:
            memo[(a, b)] = best(a, b)
        return memo[(a, b)]

    old, starts = set(bounds), {a for a, _ in bounds}
    scored = []
    for cand in neighbors(bounds, len(reading)):
        if any(reading[a] in NO_START and a not in starts for a, _ in cand):
            continue
        parts = [best_of(a, b) for a, b in cand]
        if any(p is None for p in parts):
            continue
        # 変えた文節が助詞・語尾だけ(「は」「が」など)になる案は出さない。前の文節にくっつくものなので
        if any((a, b) not in old and reading[a:b] in FUNCTION_WORDS and is_kana(p[1])
               for (a, b), p in zip(cand, parts)):
            continue
        scored.append((sum(p[0] for p in parts), [reading[a:b] for a, b in cand], [p[1] for p in parts]))
    scored.sort(key=lambda x: -x[0])
    out, seen = [], {shown}
    for _, r, t in scored:
        if "".join(t) not in seen:  # 同じ変換になる区切りは、点数の良いほうだけ
            seen.add("".join(t))
            out.append((r, t))
    return out[:k]

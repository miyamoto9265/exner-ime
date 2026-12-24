"""日本語入力のまま打った英単語を見分けて、英字のまま残す(kinoupushshitacommit → きのうpushしたcommit)。

romaji.Romaji が、かなにするたびに呼ぶ。決まり:
- 小文字の英字が続く所(数字・記号・大文字で区切る)のうち、ローマ字で読めない字(全角の英字になった字)を
  含む所だけを見る。ローマ字で読める所(made・sushi・kinou)は、どんな綴りでも日本語のまま。
  l で打つ小さい母音(login の lo → ぉ)も読めない字と同じに扱う(日本語ではまず打たないので)。
- 英単語の表(assets/english_words.txt)にあり、ローマ字で読めない字を 1 つ以上含む語だけを英字にする。
  語の始まりと終わりは、かなの切れ目(打ったキー列を、かな 1 つ分ずつ分けた切れ目)か、続けて打った所の端に限る。
  2 文字の語(pr・js)は、続けて打った所の頭だけ。
- 残りの所はローマ字として読み直す。読めない字がいちばん少なくなる分け方を選ぶ。読めない字が減らないなら何もしない。
- 読めない字の数が同じ分け方が複数あれば、語の終わりがかなの切れ目に合うもの(merge＋する > merges＋うる)、
  次に英単語の数が少なく英字の長いもの(meeting > めえting、reset > れset)にする。Mozc の辞書のコストで選ぶ案も試したが、辞書に無い英字の語はコストが高く、
  めえting・れset のように短い語を選んでしまった。

記号は扱わない(/ は ・ のまま。英単語の中にも入れない)。
"""

import functools
import logging
import re

from .config import resource_path

_LOWER_RUN = re.compile("[a-z]+")
MAX_WORD = 24
WINDOW = 40  # romaji.Romaji が見直す、後ろのキー列の字数
MAX_ALTERNATIVES = 24


@functools.lru_cache(maxsize=1)
def words():
    try:
        with open(resource_path("assets", "english_words.txt"), encoding="utf-8") as f:
            return frozenset(w for w in f.read().split("\n") if w and not w.startswith("#"))
    except OSError:
        logging.exception("英単語の表を読めませんでした")
        return frozenset()


def _parse(raw, tail=""):
    """raw をローマ字としてかなにする。[(かな, キー列)] と、読めない字の数を返す。
    tail(まだかなになっていない打ちかけ)があれば、raw＋tail を打ってかなになった分だけを返す(最後の っ が
    打ちかけの子音を待っているときに、raw だけで読み直して ｔ と数えないように)。合わなければ None。"""
    from .romaji import Romaji
    r = Romaji()
    for c in raw + tail:
        r.feed(c)
    if tail:
        if r.pending != tail:
            return None
    else:
        r.flush()
    chunks = [tuple(c) for c in r.chunks]
    return chunks, sum(1 for k, r in chunks if is_broken(k, r))


# l で打つ小さい母音(ぁぃぅぇぉ)は、日本語ではまず打たない。login・log・release・lunch などの英単語に出るので、
# 読めなかった字と同じに扱う(ltu の っ や lya の ゃ は日本語でも打つので扱わない)
SMALL_L = {"la", "li", "lu", "le", "lo"}
# kwo(くぉ)・gwo(ぐぉ)も日本語ではまず打たない。task＋wo・log＋wo のように、英単語の終わりと を が重なって
# できるので、k・g と wo の間も かなの切れ目として扱う
SPLIT_W = {k + v for k in "kg" for v in ("wa", "wi", "we", "wo")}


def is_broken(kana, raw=""):
    """ローマ字で読めなかった字(全角の英字)と、l で打った小さい母音。"""
    return (bool(kana) and all("ａ" <= c <= "ｚ" for c in kana)) or raw in SMALL_L


def readable(word):
    """英単語の綴りがローマ字としてそのまま読めるか(made・sushi)。読める語は表に入れない。"""
    got = _parse(word)
    return got is not None and got[1] == 0


def detect(chunks, word_set=None, pending="", continued=False):
    """chunks([かな, キー列] の並び)のうち、英単語を英字の 1 かたまりにした並びを返す。変えないときは None。
    英字にした語は [語, 語] になる(かなの欄も半角の英字)。pending は打ちかけのローマ字(最後の並びに続く)。
    continued なら chunks は並びの途中から始まる(頭は、続けて打った所の頭ではない)。"""
    word_set = words() if word_set is None else word_set
    if not word_set:
        return None
    out, changed, run = [], False, []
    head = [continued]  # いまの run が、続けて打った所の途中から始まるか

    def close(tail):
        nonlocal changed
        if run:
            new = _detect_run(run, word_set, tail, head[0])
            head[0] = False
            if new is not None:
                out.extend([list(c) for c in new])
                changed = True
            else:
                out.extend(run)
            run.clear()

    for k, r in chunks:
        # 大文字で始めた語の続き(Push の ush)は 1 字ずつ打ったまま入るので(k = r の 1 字)、見ない
        if _LOWER_RUN.fullmatch(r) and not (k == r and len(r) == 1):
            run.append([k, r])
        else:
            close("")
            head[0] = False
            out.append([k, r])
    close(pending if pending.isascii() and pending.isalpha() and pending.islower() else "")
    return out if changed else None


def _detect_run(run, word_set, tail="", continued=False):
    raw, n = "".join(r for _, r in run), sum(len(r) for _, r in run)
    current = [tuple(c) for c in run]

    @functools.lru_cache(maxsize=None)
    def jp(i, k):
        """raw[i:k] をローマ字だけで読んだ並びと読めない字の数。最後まで読むときは打ちかけも踏まえる。"""
        got = _parse(raw[i:k], tail if k == n else "")
        return got if got is not None else (None, 10 ** 6)

    # いまの並び(英字にした語を含む)ではなく、打ったキー列をローマ字だけで読み直したもので決める。
    # 打ち足すと js → json のように語が変わるので、毎回キー列から決め直す
    plain, plain_bad = jp(0, n)
    if plain is None:
        return None
    # 英字の語が要らなくなったら(打ち直して読めるようになった)、ローマ字だけの並びに戻す
    fallback = None if plain == current else plain
    bad, starts, at = [False] * n, {0}, 0
    for k, r in plain:
        if is_broken(k, r):
            for i in range(at, at + len(r)):
                bad[i] = True
        if r in SPLIT_W:
            starts.add(at + 1)
        at += len(r)
        starts.add(at)
    if not any(bad):
        return fallback
    # 英字にできる語: かなの切れ目で始まり、読めなかった字を含む
    eng = {}
    # 語の終わりもかなの切れ目か最後(mash＋iた のように、かなの途中で終わる語は打ち間違いのことが多い)。
    # 2 文字の語(pr・js・ok)は打ち間違いとまぎれやすいので、続けて打った所の頭だけ
    for i in sorted(starts):
        for j in range(i + 2, min(n, i + MAX_WORD) + 1):
            if (j in starts or j == n) and (j - i > 2 or (i == 0 and not continued)) and any(bad[i:j]) and raw[i:j] in word_set:
                eng.setdefault(i, []).append(j)
    if not eng:
        return fallback
    eng_starts = sorted(eng)

    @functools.lru_cache(maxsize=None)
    def best(i):
        """i から最後までの、読めない字の最小の数と、そのときの分け方(英単語の (始め, 終わり) の並び)の候補。"""
        if i == n:
            return 0, [()]
        cands = {}

        def add(cost, tails, head):
            cands.setdefault(cost, []).extend(head + t for t in tails)

        # i から英単語を置かず、次の英単語の始まり(または最後)まで日本語にする
        for k in [s for s in eng_starts if s > i] + [n]:
            c, tails = best(k) if k < n else (0, [()])
            add(jp(i, k)[1] + c, tails, ())
        # i で英単語を始める
        for j in eng.get(i, ()):
            c, tails = best(j)
            add(c, tails, ((i, j),))
        low = min(cands)
        return low, cands[low][:MAX_ALTERNATIVES]

    low, plans = best(0)
    plans = [p for p in plans if p]
    if low >= plain_bad or not plans:
        return fallback

    def build(plan):
        chunks, at = [], 0
        for i, j in plan:
            if at < i:
                chunks += jp(at, i)[0]
            chunks.append((raw[i:j], raw[i:j]))
            at = j
        if at < n:
            chunks += jp(at, n)[0]
        return chunks

    # 語の終わりがかなの切れ目に合う分け方(merge＋する > merges＋うる、push＋した > pushs＋ひた)、
    # 次に英単語の数が少なく、英字の長い分け方(meeting > めえting、json > jsおん、reset > れset)
    plan = min(dict.fromkeys(plans),
               key=lambda p: (sum(j not in starts for _, j in p), len(p), -sum(j - i for i, j in p), p))
    new = build(plan)
    return None if new == current else new

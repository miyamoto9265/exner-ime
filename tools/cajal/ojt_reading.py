"""Cajal の読みの土台: OpenJTalk で語区切りつきの読みを作る。

  words = ojt_words("3分で着いた")  ->  [("3", "さん"), ("分", "ぷん"), ("で", "で"), ...]

- 読みは NJD の read を使い、助数詞の音変化(分 ふん→ぷん、本 ほん→ぼん など)だけを pron から移す
  (pron は長音を「ー」に、助詞の「は」を「わ」に変えるので、そのままは使わない)。
- OpenJTalk は数字を漢数字に書き換えるので、元の文の字に割り当て直す。
"""
import re, unicodedata
import pyopenjtalk

def hira(s): return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)
def norm(s): return re.sub(r"[^ぁ-ゖー]", "", hira(s))

_VOICE = {}
for row in ("かが", "きぎ", "くぐ", "けげ", "こご", "さざ", "しじ", "すず", "せぜ", "そぞ", "ただ", "ちぢ", "つづ", "てで", "とど",
            "はばぱ", "ひびぴ", "ふぶぷ", "へべぺ", "ほぼぽ"):
    for c in row: _VOICE[c] = set(row) - {c}

_NUM = set("〇一二三四五六七八九十百千零何0123456789０１２３４５６７８９")
def patch(read, pron, pos, string=""):
    """read に pron の音変化(濁音・半濁音、数字の促音)だけを移す。"""
    num = bool(string) and set(string) <= _NUM
    r, p = hira(read), hira(pron.replace("’", ""))
    if r == p: return r
    if len(r) != len(p):
        # 四円 よん→よ、十分 じゅう→じゅっ のように長さが変わる場合。長音化(ー)を含まなければ pron を採る
        return p if num and "ー" not in p and "ー" not in r else r
    out = []
    for a, b in zip(r, p):
        if a != b and (b in _VOICE.get(a, ()) or (num and b == "っ" and a in "ちつくう")): out.append(b)
        else: out.append(a)
    return "".join(out)

def _k(s): return unicodedata.normalize("NFKC", s)

def ojt_words(text, chain=False):
    """[(元の文の表記, 読み(ひらがな、記号は空))] を返す。割り当てに失敗したら None。
    chain=True なら 3 つ目に「前の語に続く(同じアクセント句)」かどうかを付ける。文節の切れ目の手がかりになる。"""
    import difflib
    nodes = pyopenjtalk.run_frontend(text)
    # 元の文の字ごとに NFKC した列(1 字が複数字に広がることがあるので、元の位置を持つ)
    A, apos = [], []
    for i, c in enumerate(text):
        if c.isspace(): continue
        for d in _k(c): A.append(d); apos.append(i)
    B, bnode = [], []
    for k, n in enumerate(nodes):
        for d in _k(n["string"]): B.append(d); bnode.append(k)
    if not B: return []
    # B の各位置 → A の位置(一致区間だけ)。数字→漢数字、。→、 などは不一致区間になる
    b2a = [None] * (len(B) + 1)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
        if tag == "equal":
            for x in range(j2 - j1 + 1): b2a[j1 + x] = i1 + x
    b2a[0] = 0; b2a[len(B)] = len(A)
    starts = [None] * (len(nodes) + 1); p = 0
    for k, n in enumerate(nodes):
        starts[k] = p; p += len(_k(n["string"]))
    starts[len(nodes)] = p
    out = []; k = 0
    while k < len(nodes):
        e = k + 1
        # ノードの境目が一致区間の中に来るまで、ノードをまとめる。
        # 境目の前後が同じ元の字に乗る場合(１０ → 十 など)もまとめる
        while e < len(nodes) and (b2a[starts[e]] is None or b2a[starts[e]] >= len(A)
                                  or (b2a[starts[e]] > 0 and apos[b2a[starts[e]]] == apos[b2a[starts[e]] - 1])):
            e += 1
        s0 = b2a[starts[k]]; s1 = b2a[starts[e]]
        if s0 is None or s1 is None or s1 < s0: return None
        i0 = apos[s0] if s0 < len(A) else len(text)
        i1 = apos[s1 - 1] + 1 if s1 > s0 else i0
        rd = "".join("" if n["pos"] == "記号" else norm(patch(n["read"], n["pron"], n["pos"], n["string"])) for n in nodes[k:e])
        surf = text[i0:i1].strip()
        if surf or rd: out.append((surf, rd, nodes[k]["chain_flag"] == 1) if chain else (surf, rd))
        k = e
    return out

if __name__ == "__main__":
    import sys
    for t in sys.argv[1:] or ["3分で１０月の会社に日本人が一回行った。", "2026年11月10日、1,234円を3本払った", "四円と10分、3.5倍"]:
        print(t, ojt_words(t))

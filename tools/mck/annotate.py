"""MCK-Bench の下書きに、読みの下書きを付ける(人手確認の前の下調べ)。

読みは UniDic(unidic-lite)の書字形の読み。読みの無い文字(英字・数字・記号)はそのまま残し、
needs_check を立てる。許容解は元の文だけを入れておき、表記ゆれは人手確認で足す。

使い方: python tools/mck/annotate.py <drafts.jsonl> [--out items.jsonl]
Mozc(mozcpy。Mozc の辞書を MeCab で引く簡易版で、Exner の土台と同じ)の上位3つも付ける。
mozc_top1_correct は「Mozc なら一発で正しく変換できる文」の印で、難しさの目安と配分の調整に使う。

出力(1行1文): 下書きの欄 + {"reading", "answers": [text], "mozc": [上位3つ], "mozc_top1_correct",
                              "needs_check", "status": "draft"}
"""
import argparse
import json
import os
import random
import re

import MeCab
import unidic_lite

KANA_FIELD = 17  # tools/make_homophone_data.py と同じ
KANA = re.compile(r"^[ぁ-ゖァ-ヺー]+$")
OVERRIDE = {"私": "わたし"}  # UniDic は「わたくし」と読むが、ふだんの入力は「わたし」


def to_hiragana(s):
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


class Reader:
    def __init__(self):
        self.tagger = MeCab.Tagger("-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r " + os.devnull)

    def read(self, text):
        """(読み, 確認が要るか)"""
        out, check = [], False
        node = self.tagger.parseToNode(text)
        while node:
            s = node.surface
            if s:
                f = node.feature.split(",")
                kana = f[KANA_FIELD] if len(f) > KANA_FIELD else "*"
                if s in OVERRIDE:
                    out.append(OVERRIDE[s])
                elif KANA.match(s):
                    out.append(to_hiragana(s))  # かなは書いたまま(「は」「へ」も入力どおり)
                elif kana not in ("", "*") and KANA.match(kana):
                    out.append(to_hiragana(kana))
                else:
                    out.append(s)
                    if not re.match(r"^[、。！？!?「」『』（）()・…ー〜\s]+$", s):
                        check = True
            node = node.next
        return "".join(out), check


MOZC_DIC_DIR = os.environ.get("MOZC_DIC_DIR", "/tmp/claude-0/mozcdic")  # Mozc の辞書(読み\tlid\trid\tcost\t表記)
_mozc_idx = None


def mozc_index():
    """表記 → 読みの集合(Mozc 辞書)。無ければ空"""
    global _mozc_idx
    if _mozc_idx is None:
        _mozc_idx = {}
        import glob
        for path in sorted(glob.glob(os.path.join(MOZC_DIC_DIR, "dictionary*.txt"))):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    cols = line.rstrip("\n").split("\t")
                    if len(cols) >= 5 and KANA.match(cols[0]):
                        _mozc_idx.setdefault(cols[4], set()).add(to_hiragana(cols[0]))
    return _mozc_idx


def readings_all(tagger, word):
    """語の読みとしてあり得るもの全部。MeCab の形態素ごとに Mozc 辞書の読みを引き、活用形は語幹を付け替える。
    描き → {えがき, かき}、この歳 → {このさい, このとし}"""
    idx = mozc_index()
    node = tagger.parseToNode(word)
    out = {""}
    while node:
        if node.surface:
            f = node.feature.split(",")
            kana = to_hiragana(f[KANA_FIELD]) if len(f) > KANA_FIELD and f[KANA_FIELD] not in ("", "*") else ""
            cands = set()
            if KANA.match(node.surface):
                cands.add(to_hiragana(node.surface))
            else:
                if kana:
                    cands.add(kana)
                cands |= idx.get(node.surface, set())
                lemma = f[7] if len(f) > 7 else ""
                lbase = to_hiragana(f[18]) if len(f) > 18 and f[18] not in ("", "*") else ""
                if lemma and lemma != node.surface and kana and lbase:
                    cp = 0
                    while cp < min(len(kana), len(lbase)) and kana[cp] == lbase[cp]:
                        cp += 1
                    for L in idx.get(lemma, set()):
                        cut = len(lbase) - cp
                        if cut <= len(L):
                            cands.add(L[:len(L) - cut] + kana[cp:])
            if not cands:
                return set()
            out = {a + b for a in out for b in cands}
        node = node.next
    return out


PUNCT = "、。！？"
INDEP = {"名詞", "代名詞", "動詞", "形容詞", "形状詞", "副詞", "連体詞", "接続詞", "感動詞", "接頭辞"}
CUT_MODES = (("one", 35), ("two", 35), ("few", 30))  # 1文節 / 2文節 / 3〜4文節、の重み。句読点はまたがない


def bunsetsu(tagger, text):
    """文を文節(自立語+付属語)に切る。粗い規則: 自立語で新しい文節を始める。ただし
    接頭辞の直後、名詞の連続(複合語)、助詞「て」などの直後の非自立動詞、記号は前につなぐ。"""
    out, prev = [], None
    node = tagger.parseToNode(text)
    while node:
        s = node.surface
        if s:
            f = node.feature.split(",")
            pos, pos2 = f[0], f[1] if len(f) > 1 else ""
            new = pos in INDEP
            if prev:
                ppos, ppos2, psurf = prev
                if ppos == "接頭辞" or pos in ("補助記号", "記号") or pos2 == "接尾辞":
                    new = False
                elif pos in ("名詞", "代名詞", "形状詞") and ppos in ("名詞", "形状詞") and ppos2 != "助動詞語幹":
                    new = False  # 複合名詞
                elif pos == "動詞" and pos2 == "非自立可能" and ppos == "助詞" and psurf in ("て", "で"):
                    new = False  # 〜している、〜してみる
                elif pos == "動詞" and ppos == "名詞" and ("サ変" in ppos2 or pos2 == "非自立可能"):
                    new = False  # 転倒する、記載願います、義務付ける
                elif pos == "形容詞" and pos2 == "非自立可能" and ppos == "名詞":
                    new = False  # 気持ちよい
            if new or not out:
                out.append(s)
            else:
                out[-1] += s
            prev = (pos, pos2, s)
        node = node.next
    return out


def find_form(text, word):
    """語そのもの、無ければ活用した形(語尾を1〜2字削った語幹)を text から探す"""
    for w in (word, word[:-1], word[:-2]):
        if len(w) >= 1 and w in text and (w == word or len(w) >= max(1, len(word) - 2) and len(w) >= 1):
            if w != word and (len(w) < 2 and len(word) > 2):
                continue
            return w
    return None


def cut_target(tagger, text, word, rng):
    """種の語を含む入力単位を選ぶ。(前の部分, 対象文, 記録) を返す。
    長さは問題ごとに変え、どう切ったかは記録に残す(後から切り直せる)。"""
    word = find_form(text, word) or word
    bs = bunsetsu(tagger, text)
    pos, k = 0, None
    for i, b in enumerate(bs):
        if word in b or (word in text[pos:pos + len(b)]):
            k = i
            break
        pos += len(b)
    if k is None:  # 語が文節をまたぐ
        i = text.find(word)
        if i < 0:
            return None
        acc = 0
        for j, b in enumerate(bs):
            if acc <= i < acc + len(b):
                k = j
                break
            acc += len(b)
        if k is None:
            return None
    mode = rng.choices([m for m, _ in CUT_MODES], [w for _, w in CUT_MODES])[0]
    n = {"one": 1, "two": 2, "few": rng.choice((3, 4))}[mode]
    # 種の文節を含む n 文節。前後の広げ方は乱数で決めるが、句読点はまたがない
    st = max(0, k - rng.randint(0, n - 1))
    if k > 0 and bs[k].startswith(word) and KANA.match(word) and st == k:
        st = k - 1  # かなの補助動詞(すぎて、おきます)だけの文節にしない: 前の文節と一緒に
        n = max(n, k - st + 1)
    en = min(len(bs), st + n)
    while st < k and bs[st].rstrip()[-1:] in PUNCT:
        st += 1
    for j in range(k, en - 1):
        if bs[j].rstrip()[-1:] in PUNCT:
            en = j + 1
            break
    return "".join(bs[:st]), "".join(bs[st:en]), {"mode": mode, "bunsetsu": bs, "start": st, "end": en}


def unify_reading(r, d, reading):
    """同じ読みの組なのに MeCab の読みが語ごとに違うとき(描き=えがき/書き=かき)、組でそろえる。
    多数派の読み、同数なら取り違え先の読みを採る。(読み, 直した記録) を返す"""
    words = d.get("set_words") or d.get("seed_pair")
    w = d.get("seed_word")
    if not words or not w or w not in words:
        return reading, None
    rs = {x: r.read(x)[0] for x in words}
    if len(set(rs.values())) == 1:
        return reading, None
    # 全部の語に共通してあり得る読み(描き{えがき,かき}∩書き{かき}=かき)。無ければ多数派
    shared = None
    for x in words:
        a = readings_all(r.tagger, x)
        shared = a if shared is None else shared & a
    from collections import Counter
    cnt = Counter(rs.values())
    if shared and len(shared) == 1:
        target = next(iter(shared))
    elif shared and any(v in shared for v in rs.values()):
        target = max((v for v in rs.values() if v in shared), key=lambda v: cnt[v])
    else:
        best = max(cnt.values())
        cands = [v for v, c in cnt.items() if c == best]
        if len(cands) != 1:
            return reading, None
        target = cands[0]
    mine = rs[w]
    form = find_form(d["text"], w) or w
    mine_form = r.read(form)[0]
    if mine == target or mine_form not in reading:
        return reading, None
    # 活用形は語幹の読みだけ差し替える(描き→えがき の えが の部分)
    common = 0
    while common < min(len(mine), len(target)) and mine[-1 - common] == target[-1 - common]:
        common += 1
    old = mine[:len(mine) - common] if common else mine
    new = target[:len(target) - common] if common else target
    if not old or old not in mine_form:
        return reading, None
    new_form = mine_form.replace(old, new, 1)
    return reading.replace(mine_form, new_form, 1), {"from": mine_form, "to": new_form, "words": rs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("drafts")
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-chunk", action="store_true", help="文全体を対象文にする(区切らない)")
    ap.add_argument("--cut-seed", type=int, default=0, help="切る長さを選ぶ乱数の種(項目 id と合わせて決める)")
    args = ap.parse_args()
    r = Reader()
    try:
        import mozcpy
        mozc = mozcpy.Converter()
    except ImportError:
        mozc = None
        print("mozcpy が無いので Mozc の印は付けません")
    out = open(args.out or args.drafts.replace("drafts", "items"), "w", encoding="utf-8")
    with open(args.drafts, encoding="utf-8") as f:
        items = [json.loads(line) for line in f]
    items = [d for d in items if d.get("text")]
    for d in items:
        cut = None
        if not args.no_chunk and d.get("seed_word"):
            rng = random.Random(f"{args.cut_seed}:{d.get('id')}")
            cut = cut_target(r.tagger, d["text"], d["seed_word"], rng)
        if cut:
            d["full_text"] = d["text"]
            d["context"] = (d.get("context") or "") + cut[0]
            d["text"] = cut[1]
            d["cut"] = dict(cut[2], seed=args.cut_seed)
        reading, check = r.read(d["text"])
        reading, fixed = unify_reading(r, d, reading)
        d.update(reading=reading, answers=[d["text"]], needs_check=check, status="draft", notes=[])
        if fixed:
            d["reading_unified"] = fixed
        if mozc:
            d["mozc"] = mozc.convert(reading, n_best=3)
            d["mozc_top1_correct"] = bool(d["mozc"]) and d["mozc"][0] in d["answers"]
    # 文脈の対は、両方の読みが同じでなければ問題にならない
    pairs = {}
    for d in items:
        if d.get("pair_id"):
            pairs.setdefault(d["pair_id"], []).append(d)
    for ds in pairs.values():
        if len(ds) != 2 or ds[0]["reading"] != ds[1]["reading"]:
            for d in ds:
                d["needs_check"] = True
                d["notes"].append("対の読みが一致しない")
    for d in items:
        out.write(json.dumps(d, ensure_ascii=False) + "\n")
    print(len(items), "文")


if __name__ == "__main__":
    main()

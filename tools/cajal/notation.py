"""表記の方針表(notation_rules.json)に沿って、同じ読みで書き方が割れている語を片方にそろえる。

方針表は 2026-11-11 にユーザーが語ごとに決めたもの(「両方残す」の語は規則に入っていない)。
読みは変わらないので、表記(本文)だけを書き換える。MeCab(unidic-lite) の語彙素・語彙素読み・書字形基本形で語を特定する。
"""
import json, os, re
import MeCab, unidic_lite

_KATA = re.compile(r"^[ァ-ヶー]+$")
_KANA = re.compile(r"^[ぁ-ゖァ-ヶー]+$")
_HIRA = re.compile(r"^[ぁ-ゖー]+$")

def _hira(s): return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)

def _stems(a, b):
    """基本形 a→b の書き換えを、活用しない頭の部分どうしの置き換えにする(分かる→わかる なら 分→わ)。"""
    k = 0
    while k < min(len(a), len(b)) - 1 and a[-1 - k] == b[-1 - k]: k += 1
    return (a[:len(a) - k], b[:len(b) - k]) if k else (a, b)

_SKIP = {("子供", "こども")}      # 「こども」は制度名・題名(こども園、こどものうた)が多いので書き換えない

class Normalizer:
    def __init__(self, path=None):
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "notation_rules.json")
        self.tg = MeCab.Tagger('-d "%s"' % unidic_lite.DICDIR)
        self.rules = {}
        for r in json.load(open(path, encoding="utf-8")):
            for f in r["from"]:
                if (r["to"], f) in _SKIP: continue
                if _KANA.match(f) and _KANA.match(r["to"]) and _hira(f) != _hira(r["to"]): continue   # 読みが違う(プレイ/プレー、サーバ/サーバー、まぁ/まあ)。打った読みで決まるのでそろえない
                self.rules[(r["lemma"], r["lform"], f)] = (r["to"],) + _stems(f, r["to"])
        self.count = {}

    def normalize(self, text):
        self.risky = False                                       # 直前の normalize で、ひらがな以外に寄せた箇所があったか
        toks, nd = [], self.tg.parseToNode(text)
        while nd:
            if nd.surface: toks.append((nd.surface, nd.feature.split(",")))
            nd = nd.next
        if "".join(s for s, _ in toks) != text: return text          # 空白などで字がずれる文は触らない
        out, changed, title = [], False, 0
        for i, (s, ft) in enumerate(toks):
            title += s.count("『") - s.count("』")                      # 『』の中は作品名なので触らない
            r = self.rules.get((ft[7], _hira(ft[6]), ft[10])) if len(ft) > 10 and title <= 0 else None
            if r and self._ok(toks, i, ft, r):
                to, sa, sb = r
                if s.startswith(sa):
                    s = sb + s[len(sa):]; changed = True
                    if not _HIRA.match(to): self.risky = True      # 漢字・カタカナに寄せた箇所は、読みの道具が読み違えることがある(充分→十分 を じっぷん)
                    self.count[to] = self.count.get(to, 0) + 1
            out.append(s)
        return "".join(out) if changed else text

    @staticmethod
    def _ok(toks, i, ft, r):
        to = r[0]
        if ft[1] == "固有名詞": return False
        if to == "行う" and toks[i][0].endswith("っ"): return False        # 「行なった」は「いった」と読み分けるための書き方なので残す
        prev = toks[i - 1] if i else ("", [""])
        nxt = toks[i + 1] if i + 1 < len(toks) else ("", [""])
        # 名前・複合語の一部らしいものは触らない(プレイステーション、申込書、こども園、子ども・子育て支援 など)
        if _KATA.match(to) and (_KATA.match(prev[0]) or _KATA.match(nxt[0])): return False
        src = toks[i][0]
        if _KATA.match(src) and (_KATA.match(prev[0]) or _KATA.match(nxt[0])): return False
        if src == "なか" and nxt[0][:1] == "な": return False            # 「なかなか」の切り誤り
        if ft[0] == "名詞" and _HIRA.match(src) and not _HIRA.match(to) and (nxt[1][0] in ("名詞", "接尾辞") or prev[1][0] in ("名詞", "接頭辞")): return False
        if ft[0] == "名詞" and sum(map(bool, map(_HIRA.match, to))) > sum(map(bool, map(_HIRA.match, src))) and not _HIRA.match(src) \
           and (nxt[1][0] in ("名詞", "接尾辞") or prev[1][0] == "名詞"): return False      # 送り仮名を足す規則は複合語では使わない(申込書・事務取扱)
        if not _HIRA.match(src) and _HIRA.match(to) and prev[1][0] in ("名詞", "接尾辞") and ft[0] in ("名詞", "副詞", "形状詞"): return False   # 具沢山・盛り沢山(連濁する複合語)
        if nxt[0] in ("・", "･") or prev[0] in ("・", "･"): return False
        return True

if __name__ == "__main__":
    import sys
    n = Normalizer()
    for line in sys.stdin:
        t = line.rstrip("\n"); u = n.normalize(t)
        print(u if u == t else t + "\n → " + u)

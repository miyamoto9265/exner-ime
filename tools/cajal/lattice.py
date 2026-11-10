"""語ごとの読みの候補(網)を作り、Claude の読み(文全体)を語に割り当てる。

  python lattice.py output.jsonl mozcdic_dir out.jsonl
出力の各行: {"text", "words": [[表記, [候補...], 正解の番号 or -1], ...], "ok": 網で再現できたか}
"""
import json, sys, glob, collections, re
from ojt_reading import ojt_words, norm, _VOICE

def load_mozc(d):
    m = collections.defaultdict(dict)
    for f in sorted(glob.glob(d + "/dictionary0*.txt")):
        for l in open(f, encoding="utf-8"):
            p = l.rstrip("\n").split("\t")
            if len(p) < 5: continue
            r, c, s = p[0], int(p[3]), p[4]
            if s == r: continue
            if c < m[s].get(r, 1 << 30): m[s][r] = c
    return m

_KANJI = re.compile(r"[一-鿿々〆ヶ0-9０-９]")
def variants(r):
    """連濁・半濁音(語頭)と促音化(語末)の別形。"""
    out = set()
    if not r: return out
    for v in _VOICE.get(r[0], ()): out.add(v + r[1:])
    if len(r) >= 2 and r[-1] in "ちつくき": out.add(r[:-1] + "っ")
    if r.endswith("じゅう"): out.add(r[:-1] + "っ"); out.add(r[:-3] + "じっ")
    return out

def candidates(surf, ojt, mozc, extra=None, top=6):
    """語の読みの候補。先頭は必ず OpenJTalk の読み。"""
    if not ojt and not _KANJI.search(surf): return [ojt]
    c = [ojt]
    if _KANJI.search(surf):
        base = [ojt] + [r for r, _ in sorted(mozc.get(surf, {}).items(), key=lambda x: x[1])[:top]]
        if extra: base += extra.get(surf, [])
        for r in base:
            if r not in c: c.append(r)
        for r in list(c):
            for v in sorted(variants(r)):
                if v not in c: c.append(v)
    return c

def align(words, gold, mozc, extra=None, span=3):
    """words=[(表記, OJT読み)]、gold=文の読み。網の中で gold に一致する道を探す。
    返り値 (ok, [(表記, 候補, 正解番号)]). まとめた語(複合語)は 1 語として返す。"""
    n = len(words)
    arcs = [[] for _ in range(n)]            # arcs[i] = [(j, 表記, 候補)]
    for i in range(n):
        arcs[i].append((i + 1, words[i][0], candidates(words[i][0], words[i][1], mozc, extra)))
        for j in range(i + 2, min(n, i + span) + 1):
            s = "".join(w for w, _ in words[i:j]); o = "".join(r for _, r in words[i:j])
            rs = [r for r in list(mozc.get(s, {})) + (extra.get(s, []) if extra else []) if r != o]
            if rs and _KANJI.search(s): arcs[i].append((j, s, [o] + rs))
    INF = 1 << 30
    best = [dict() for _ in range(n + 1)]    # best[i][p] = (cost, back)
    best[0][0] = (0, None)
    for i in range(n):
        for p, (c0, _) in list(best[i].items()):
            for a, (j, s, cs) in enumerate(arcs[i]):
                for k, r in enumerate(cs):
                    if gold.startswith(r, p):
                        cost = c0 + (0 if k == 0 and j == i + 1 else 1 if j == i + 1 else 2)
                        q = p + len(r)
                        if cost < best[j].get(q, (INF,))[0]: best[j][q] = (cost, (i, p, a, k))
    if len(gold) in best[n]:
        out = []; i, p = n, len(gold)
        while i:
            _, (pi, pp, a, k) = best[i][p]
            j, s, cs = arcs[pi][a]; out.append((s, cs, k)); i, p = pi, pp
        return True, out[::-1]
    return False, best

def harvest(words, gold, best):
    """再現できなかった文から、(表記のまとまり, Claude の読み) を 1 か所だけ取り出す。"""
    n = len(words)
    # 前から届く最も遠い語境界と、後ろから届く境界を探す
    rev = [set() for _ in range(n + 1)]; rev[n].add(len(gold))
    for i in range(n - 1, -1, -1):
        r = words[i][1]
        for q in rev[i + 1]:
            if gold.endswith(r, 0, q): rev[i].add(q - len(r))
    for size in range(1, 5):
        for i in range(0, n - size + 1):
            j = i + size
            for p in best[i]:
                qs = [q for q in rev[j] if q > p]
                if qs and len(qs) == 1:
                    s = "".join(w for w, _ in words[i:j])
                    if 0 < qs[0] - p <= 4 * len(s) + 2: return s, gold[p:qs[0]]
    return None

if __name__ == "__main__":
    rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8")]
    mozc = load_mozc(sys.argv[2])
    ok = tot = amb = nodes = first = 0; hv = collections.Counter(); fails = []
    with open(sys.argv[3], "w", encoding="utf-8") as o:
        for r in rows:
            w = ojt_words(r["text"])
            if w is None: continue
            tot += 1
            good, res = align(w, r["claude"], mozc)
            if good:
                ok += 1
                for s, cs, k in res:
                    nodes += 1; amb += len(cs) > 1; first += k == 0
                o.write(json.dumps({"text": r["text"], "ok": True, "words": res}, ensure_ascii=False) + "\n")
            else:
                h = harvest(w, r["claude"], res)
                if h: hv[h] += 1
                else: fails.append(r["text"])
                o.write(json.dumps({"text": r["text"], "ok": False, "ojt": w, "claude": r["claude"], "harvest": h}, ensure_ascii=False) + "\n")
    print(f"文 {tot}  網で再現 {ok} ({100*ok/tot:.1f}%)  語 {nodes}  候補が複数 {100*amb/nodes:.1f}%  OJT が正解 {100*first/nodes:.2f}%")
    print("取り出せた新しい読み", sum(hv.values()), "種類", len(hv), " 取り出せず", len(fails))
    for (s, r), c in hv.most_common(40): print(" ", s, r, c)
    json.dump([[s, r, c] for (s, r), c in hv.most_common()], open(sys.argv[3] + ".harvest.json", "w", encoding="utf-8"), ensure_ascii=False)
    for t in fails[:15]: print("  x", t[:70])

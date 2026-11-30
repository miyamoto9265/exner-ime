"""読みの検査セットを作る: Claude の読みと v3(MeCab) の読みが違う文節を集める。

  python reading_probe.py output.jsonl mozcdic_dir probe.jsonl
各行: {"ctx", "surface", "claude": 読み, "v3": 読み or null, "diff": bool, "src"}
diff=True の行は、同じ表記に 2 つの読みがある。変換モデルに両方を入れて、どちらで正しく変換できるかを比べる。
"""
import json, sys, difflib, random, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ojt_reading import ojt_words, norm
from lattice import load_mozc, align

def windows(text, claude, v3, mozc):
    w = ojt_words(text, chain=True)
    if not w: return []
    ok, res = align([(s, r) for s, r, _ in w], claude, mozc, span=1)
    if not ok: return []
    reads = [cs[k] for _, cs, k in res]
    # Claude の読みの位置 → v3 の読みの位置(一致区間だけ)
    c2v = [None] * (len(claude) + 1)
    for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, claude, v3, autojunk=False).get_opcodes():
        if t == "equal":
            for x in range(i2 - i1 + 1): c2v[i1 + x] = j1 + x
    out, i, p, pos = [], 0, 0, 0
    n = len(w)
    starts_c, starts_t = [], []
    for (s, _, _), r in zip(w, reads):
        a = text.find(s, pos) if s else pos
        if a < 0: return []
        starts_t.append(a); pos = a + len(s); starts_c.append(p); p += len(r)
    starts_c.append(p)
    while i < n:
        if not reads[i]: i += 1; continue
        j = i + 1
        while j < n and reads[j] and w[j][2]: j += 1          # 同じアクセント句の語をつなぐ
        a, z = starts_c[i], starts_c[j]
        if 2 <= z - a <= 20:
            surface = text[starts_t[i]:starts_t[j - 1] + len(w[j - 1][0])]
            va, vz = c2v[a], c2v[z]
            vr = v3[va:vz] if va is not None and vz is not None else None
            if vr is not None and " " not in surface:
                out.append({"ctx": text[:starts_t[i]][-64:], "surface": surface, "claude": claude[a:z], "v3": vr, "diff": vr != claude[a:z]})
        i = j
    return out

if __name__ == "__main__":
    rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8")]
    mozc = load_mozc(sys.argv[2]); rng = random.Random(0); D, S = [], []
    for r in rows:
        for x in windows(r["text"], r["claude"], norm(r["rseg"].replace("|", "")), mozc):
            x["src"] = r["src"]; (D if x["diff"] else S).append(x)
    rng.shuffle(S)
    with open(sys.argv[3], "w", encoding="utf-8") as o:
        for x in D + S[:2000]: o.write(json.dumps(x, ensure_ascii=False) + "\n")
    print("読みが違う文節", len(D), "同じ文節", len(S), "(2000 個を使う)")
    for x in rng.sample(D, 25): print(" ", x["surface"], "| Claude", x["claude"], "| v3", x["v3"])

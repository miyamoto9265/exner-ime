"""Cajal の読み(OpenJTalk 土台、MeCab と食い違う語は外す)で学習例を切る試し。
  python cajal_trial.py dev-0000.jsonl.gz [文書数] [例を出す数]"""
import gzip, json, random, sys, difflib, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cut
from ojt_reading import ojt_words, norm

def cajal_words(text, v3_reading):
    """(表記の列, 読みの列, 怪しい語の番号) を返す。v3_reading は MeCab の読み(区切りなしでよい)。"""
    w = ojt_words(text, chain=True)
    if not w: return None
    surf, read = [s for s, _, _ in w], [r for _, r, _ in w]
    starts = [not c for _, _, c in w]
    o, v = "".join(read), norm(v3_reading)
    mark = [0] * (len(o) + 1)
    for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, v, autojunk=False).get_opcodes():
        if t != "equal":
            for k in range(i1, max(i2, i1 + 1)): mark[min(k, len(o))] = 1
    bad, p = set(), 0
    for i, (s, r, _) in enumerate(w):
        if (r and any(mark[p:p + len(r)])) or (not r and not cut.is_punct(s)): bad.add(i)
        p += len(r)
    if mark[len(o)] and w: bad.add(len(w) - 1)
    return surf, read, bad, starts

if __name__ == "__main__":
    path, ndocs, nshow = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 20000, int(sys.argv[3]) if len(sys.argv) > 3 else 30
    sents = []; nsent = 0
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for d, line in enumerate(f):
            if d >= ndocs: break
            doc = json.loads(line)
            for s, r in doc["sents"]:
                if not r: continue
                nsent += 1
                x = cajal_words(s.replace("|", ""), r.replace("|", ""))
                if x: sents.append((doc["src"],) + x)
    rng = random.Random(0)
    w = cut.calibrate([(s, r) for _, s, r, _, _ in sents], rng)
    L = []; tot = used = nbad = nw = 0
    for _, surf, read, bad, st in sents:
        tot += sum(len(r) for r in read); nw += sum(1 for r in read if r); nbad += sum(1 for i in bad if read[i])
        for _, r, _ in cut.cut_sentence(surf, read, rng, w, bad=bad, starts=st): L.append(len(r)); used += len(r)
    L.sort(); b = lambda a, z: round(100 * sum(a <= x <= z for x in L) / len(L), 1)
    print("文", nsent, "読めた文", len(sents), "例", len(L), "1文あたり", round(len(L) / len(sents), 2), "中央", L[len(L) // 2])
    print("1-5", b(1, 5), "6-10", b(6, 10), "11-20", b(11, 20), "| 使えた読みの字", round(100 * used / tot, 1), "% | 怪しい語", round(100 * nbad / nw, 2), "%")
    rng2 = random.Random(1)
    for src, surf, read, bad, st in rng2.sample(sents, nshow):
        print(f"\n[{src}] {''.join(surf)}" + ("   外した語: " + " ".join(f"{surf[i]}({read[i]})" for i in sorted(bad)) if bad else ""))
        for head, r, s in cut.cut_sentence(surf, read, rng2, w, bad=bad, starts=st): print(f"   {r} → {s}")

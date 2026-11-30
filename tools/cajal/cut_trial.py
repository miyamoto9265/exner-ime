"""切り方の試し: 長さの分布と例を出す。使い方: python cut_trial.py dev-0000.jsonl.gz [文書数] [例を出す数]"""
import gzip, json, random, sys
sys.path.insert(0, __import__("os").path.dirname(__file__))
import cut

path, ndocs, nshow = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 20000, int(sys.argv[3]) if len(sys.argv) > 3 else 40
sents, docs = [], []
with gzip.open(path, "rt", encoding="utf-8") as f:
    for d, line in enumerate(f):
        if d >= ndocs:
            break
        doc = json.loads(line)
        ss = [(s.split("|"), r.split("|")) for s, r in doc["sents"] if r]
        sents += ss
        docs.append((doc["src"], ss))
rng = random.Random(0)
w = cut.calibrate(sents, rng)
print("直した重み", [round(x, 4) for x in w[1:]])
L, total_chars, used_chars = [], 0, 0
for surf, read in sents:
    total_chars += sum(len(r) for s, r in zip(surf, read) if not cut.is_punct(s))
    for _, r, _ in cut.cut_sentence(surf, read, rng, w):
        L.append(len(r)); used_chars += len(r)
L.sort()
b = lambda a, z: round(100 * sum(a <= x <= z for x in L) / len(L), 1)
print("文", len(sents), "例", len(L), "1文あたり", round(len(L) / len(sents), 2), "中央", L[len(L) // 2], "平均", round(sum(L) / len(L), 1))
print("1-5", b(1, 5), "6-10", b(6, 10), "11-20", b(11, 20), "| 使えた読みの字", round(100 * used_chars / total_chars, 1), "%")
print("字数ごと%", [round(100 * L.count(k) / len(L), 1) for k in range(1, 21)])
rng2 = random.Random(1)
for src, ss in rng2.sample(docs, nshow):
    if not ss:
        continue
    surf, read = rng2.choice(ss)
    print(f"\n[{src}] {''.join(surf)}")
    for head, r, s in cut.cut_sentence(surf, read, rng2, w):
        print(f"   {r} → {s}")

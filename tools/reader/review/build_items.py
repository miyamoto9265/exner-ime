import json, sys, random, re, difflib, collections
sys.path.insert(0, "/home/user/exner-ime/tools/cajal")
from ojt_reading import ojt_words
R = "/home/user/rm/"
# ---- tab1
W = json.load(open(R + "wordpairs.json"))
words = []
for i, x in enumerate(W):
    words.append({"id": "w%d" % i, "s": x["surf"], "a": x["a"], "b": x["b"], "n": x["n"], "tot": x["tot"], "ex": x["ex"][:3], "l": x["label"]})
# ---- tab2
d = json.load(open(R + "evalsys.json")); gold = d["gold"]; S = d["sys"]
J = {}
for l in open(R + "judge.jsonl"):
    r = json.loads(l); J[r["text"]] = r["ok"]
def vote(t):
    a, b, c = S["s3_lat"][t], S["s3_free"][t], S["ojt"][t]
    return a if a == b else (c if b == c else a)
names = [("gold", "Claude(基準)"), ("ojt", "OpenJTalk"), ("m130", "encoder 130m"), ("s3_lat", "decoder 3b 網"), ("vote", "多数決")]
def diffseg(a, others):
    mark = [False] * len(a)
    for o in others:
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, o, autojunk=False).get_opcodes():
            if tag != "equal":
                for k in range(max(i1 - (i1 == i2), 0), min(max(i2, i1 + 1), len(a))): mark[k] = True
    out = []
    for ch, m in zip(a, mark):
        if out and out[-1][1] == m: out[-1][0] += ch
        else: out.append([ch, m])
    return [[s, 1 if m else 0] for s, m in out]
ev = []; kinds = collections.Counter()
for t in gold:
    if t not in J: continue
    ok = J[t]
    cand = collections.OrderedDict()
    for k, lab in names:
        p = gold[t] if k == "gold" else (vote(t) if k == "vote" else S[k][t])
        cand.setdefault(p, []).append(lab)
    if len(cand) < 2: continue
    g = gold[t]
    gbad = not ok.get(g, True)
    nok = sum(1 for p in cand if ok.get(p, p == g))
    topbad = [k for k in ("m130", "s3_lat", "vote") if not ok.get(vote(t) if k == "vote" else S[k][t], False)]
    kind = "gbad" if gbad else ("multi" if nok > 1 else ("sys" if topbad else None))
    if not kind: continue
    kinds[kind] += 1
    cs = []
    ps = list(cand)
    for p in ps:
        cs.append({"seg": diffseg(p, [q for q in ps if q != p]), "by": cand[p], "j": 1 if ok.get(p, p == g) else 0})
    ev.append({"t": t, "k": kind, "c": cs})
print(kinds)
rnd = random.Random(1)
sysi = [e for e in ev if e["k"] == "sys"]; rnd.shuffle(sysi)
keep = [e for e in ev if e["k"] != "sys"] + sysi[:max(0, 300 - sum(1 for e in ev if e["k"] != "sys"))]
order = {"gbad": 0, "multi": 1, "sys": 2}
keep.sort(key=lambda e: order[e["k"]])
for i, e in enumerate(keep): e["id"] = "e%d" % i
print("eval items", len(keep), "sys total", len(sysi))
# ---- tab3
lines = open(R + "up/code/reader/silver-180k.jsonl").read().splitlines()
rnd = random.Random(7); pick = rnd.sample(lines, 230); sm = []
def hira(s): return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)
for l in pick:
    r = json.loads(l); t = r["text"]
    try: w = ojt_words(t)
    except Exception: continue
    if "".join(x[1] for x in w) != r["claude"]: continue
    seg = []
    for s, rd in w:
        if re.search(r"[一-鿿々〆ヶ0-9０-９A-Za-zＡ-Ｚａ-ｚ]", s) and rd: seg.append([s, rd])
        elif seg and isinstance(seg[-1], str): seg[-1] += s
        else: seg.append(s)
    sm.append({"id": "s%d" % len(sm), "t": t, "seg": seg})
    if len(sm) == 200: break
print("sample", len(sm), sm[0])
json.dump({"words": words, "eval": keep, "sample": sm}, open("items.json", "w"), ensure_ascii=False, separators=(",", ":"))

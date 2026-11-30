"""揺れを許す評価: judge_variants.py の判定で、各システムの文一致を数え直す。
  python rescore.py evalsys.json judge.jsonl"""
import json, sys, collections
d = json.load(open(sys.argv[1], encoding="utf-8")); gold = d["gold"]
J = {}
for l in open(sys.argv[2], encoding="utf-8"):
    r = json.loads(l); J[r["text"]] = r["ok"]
n = len(gold)
gbad = [t for t in gold if t in J and not J[t].get(gold[t], True)]
multi = sum(1 for t in J if sum(J[t].values()) > 1); none = sum(1 for t in J if not any(J[t].values()))
print(f"文 {n}  判定した文 {len(J)}  基準(Claude の読み)が誤りと判定 {len(gbad)} ({100*len(gbad)/n:.1f}%)  正しい読みが複数 {multi}  どれも誤り {none}")
def ok(t, p): return J[t][p] if t in J and p in J[t] else p == gold[t]
rows = []
for name, s in d["sys"].items():
    strict = sum(s[t] == gold[t] for t in gold); loose = sum(ok(t, s[t]) for t in gold)
    rows.append((loose, name, strict))
for loose, name, strict in sorted(rows, reverse=True): print(f"{name:10s} 厳密 {100*strict/n:5.1f}  揺れを許す {100*loose/n:5.1f}")
S = d["sys"]
def combo(label, f):
    print(f"{label:34s} 厳密 {100*sum(f(t)==gold[t] for t in gold)/n:5.1f}  揺れを許す {100*sum(ok(t,f(t)) for t in gold)/n:5.1f}")
if "s3_free" in S and "s3_lat" in S:
    combo("多数決(s3_lat, s3_free, ojt)", lambda t: S["s3_lat"][t] if S["s3_lat"][t]==S["s3_free"][t] else (S["ojt"][t] if S["s3_free"][t]==S["ojt"][t] else S["s3_lat"][t]))
    combo("多数決(m130, s3_lat, ojt)", lambda t: S["m130"][t] if S["m130"][t] in (S["s3_lat"][t], S["ojt"][t]) else (S["s3_lat"][t] if S["s3_lat"][t]==S["ojt"][t] else S["m130"][t]))
    print("どれかが正しい(全システム) %.1f" % (100*sum(any(ok(t, s[t]) for s in S.values()) for t in gold)/n))

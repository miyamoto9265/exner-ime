"""decoder の下地学習用データ: Dejerine v3 読み付きデータの文のうち、OpenJTalk の読みと v3(MeCab)の読みが一致する文だけを取り出す。
  python make_silver.py train-0031.jsonl.gz exclude.jsonl out.jsonl [件数]
exclude.jsonl は {"text"} を持つ行(評価・仕上げ用の 2 万文)で、同じ文は入れない。出力は {"text", "claude"}(列名は dec_train.py に合わせただけで、読みは OpenJTalk)。"""
import gzip, json, sys, re, random, multiprocessing as mp
sys.path.insert(0, __file__.rsplit("/", 2)[0] + "/cajal")
def hira(s): return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)
def norm(s): return re.sub(r"[^ぁ-ゖー]", "", hira(s))
def work(item):
    from ojt_reading import ojt_words
    t, r = item
    try: w = ojt_words(t)
    except Exception: return None
    if not w: return None
    o = "".join(x[1] for x in w)
    return (t, o) if o == r and o else ("", "")
if __name__ == "__main__":
    src, exc, outp = sys.argv[1:4]; want = int(sys.argv[4]) if len(sys.argv) > 4 else 300000
    ex = {json.loads(l)["text"] for l in open(exc, encoding="utf-8")}
    items = []; seen = set()
    for l in gzip.open(src, "rt", encoding="utf-8"):
        d = json.loads(l); k = 0
        for s, r in d["sents"]:
            if r is None: continue
            t = s.replace("|", "")
            if not (8 <= len(t) <= 60) or t in ex or t in seen or not re.search(r"[一-鿿]", t): continue
            seen.add(t); items.append((t, norm(r))); k += 1
            if k >= 6: break          # 1 文書から 6 文まで
    random.Random(0).shuffle(items); items = items[:int(want * 1.35)]
    n = agree = 0
    with mp.Pool(4) as p, open(outp, "w", encoding="utf-8") as f:
        for res in p.imap(work, items, chunksize=500):
            if res is None: continue
            n += 1
            if res[0] and agree < want:
                agree += 1; f.write(json.dumps({"text": res[0], "claude": res[1]}, ensure_ascii=False) + "\n")
    print("候補", len(items), "読めた", n, "一致して採用", agree, f"一致率 {100*agree/max(n,1):.1f}%")

"""Cajal 形式の読み付きデータを作る: v3 の読み付きデータ(MeCab)を OpenJTalk で読み直す。

  python build_data.py in.jsonl.gz out.jsonl.gz [--max-sents N] [--part K/N]
  python build_data.py --calibrate out1.jsonl.gz ... > cajal_weights.json

出力の各行: {"src", "doc", "sents": [[表記 "語|語", OpenJTalk の読み "よみ|よみ"] or [文, null]],
             "cj": [{"s": 文節の頭なら 1 の列, "alt": {語の番号: v3(MeCab) の読み}, "x": [読みの無い記号の番号]} or null]}
OpenJTalk と v3 の読みが食い違う語は、続くものを 1 語にまとめて alt に v3 側の読みを入れる
(v3 側の読みを切り出せないときは ""。その語はどの読み方でも例に入れない)。
tools/train_werni.py --cajal {mecab,ojt,excl} がこの形式を読む。

OpenJTalk の読みに、次の直しを重ねる(--no-fix で切る):
- reading_policy.json: 人が判断した読みの方針のうち「Claude の読みだけ正しい」とした語は、その読みに置き換える。
- word_fix.py: 方・行っ・所・家 は読み分けモデル(--word-reader 重み)で直す。筋 は規則で直し、決められない文は文脈だけに使う。
- unify_pairs.json: 同じ読みで送りがな・かな書きが違うだけの組は、決めた書き方にそろえる(語の単位で、読みも一致するときだけ)。
"""
import gzip, json, sys, difflib, os, argparse, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cut
from ojt_reading import ojt_words, norm

# 全角の数字・英字は半角にそろえる(2026-11-11 決定)。書き手の癖で割れているだけで、読みからは決まらないため
_HALF = {c: c - 0xFEE0 for r in ((0xFF10, 0xFF1A), (0xFF21, 0xFF3B), (0xFF41, 0xFF5B)) for c in range(*r)}
HALF_ON = True
def half(s): return s.translate(_HALF) if HALF_ON else s

def convert(text, v3_reading, w=None):
    """w は ojt_words(text, chain=True) の結果(読みや表記を直したものでもよい)。無ければここで作る。"""
    if w is None: w = ojt_words(text, chain=True)
    if not w: return None
    o, v = "".join(r for _, r, _ in w), norm(v3_reading)
    n = len(o)
    lo = [None] * (n + 1); hi = [None] * (n + 1); mark = [0] * (n + 1)   # lo/hi: 境目が差に接するとき、差の手前/後ろ側の位置
    for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, v, autojunk=False).get_opcodes():
        if t == "equal":
            for x in range(i2 - i1 + 1):
                if lo[i1 + x] is None: lo[i1 + x] = j1 + x
                hi[i1 + x] = j1 + x
        else:
            for k in range(i1 - (i1 == i2 and i1 > 0), max(i2, i1 + 1)): mark[min(k, n)] = 1   # 挿入は前後の字の両方に付ける
    if lo[0] is None: lo[0] = 0
    hi[n] = len(v)
    pos, p = [], 0
    for _, r, _ in w: pos.append(p); p += len(r)
    pos.append(p)
    dis = [bool(r) and any(mark[pos[i]:pos[i + 1]]) for i, (_, r, _) in enumerate(w)]
    surf, read, st, alt, xs = [], [], [], {}, []
    i = 0
    while i < len(w):
        if not dis[i]:
            s, r, c = w[i]
            if not r and cut.is_punct(s): r = s        # 句読点・かっこは v3 と同じく読み=表記(読みから落とすと、表記にだけ記号が付いた例ができる)
            elif not r: xs.append(len(surf))
            surf.append(s); read.append(r); st.append("0" if c else "1"); i += 1; continue
        j = i
        while j < len(w) and (dis[j] or (not w[j][1] and j + 1 < len(w) and dis[j + 1] and not cut.is_punct(w[j][0]))): j += 1
        a, z = pos[i], pos[j]
        va, vz = lo[a], hi[z]
        if "|" in "".join(x[0] for x in w[i:j]): return None
        alt[str(len(surf))] = v[va:vz] if va is not None and vz is not None and vz > va else ""
        surf.append("".join(x[0] for x in w[i:j])); read.append(o[a:z]); st.append("0" if w[i][2] else "1"); i = j
    if any("|" in s for s in surf): return None
    d = {"s": "".join(st)}
    if alt: d["alt"] = alt
    if xs: d["x"] = xs
    return half("|".join(surf)), "|".join(read), d

def load(path, limit=1 << 60):
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            doc = json.loads(line)
            for (s, r), c in zip(doc["sents"], doc["cj"]):
                if r and c:
                    out.append((s.split("|"), r.split("|"), {int(k) for k in c.get("alt", {})} | set(c.get("x", ())), [x == "1" for x in c["s"]]))
            if len(out) >= limit: break
    return out

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("files", nargs="+"); ap.add_argument("--max-sents", type=int, default=0)
    ap.add_argument("--part", default=""); ap.add_argument("--calibrate", action="store_true"); ap.add_argument("--no-notation", action="store_true"); ap.add_argument("--no-half", action="store_true"); ap.add_argument("--keep-unread", action="store_true")
    ap.add_argument("--no-fix", action="store_true", help="読みの直しと組の寄せをしない"); ap.add_argument("--word-reader", default="", help="方・行っ・所・家 の読み分けモデルの重み(word_reader.pt)。無ければモデルの直しだけ省く"); ap.add_argument("--threads", type=int, default=1)
    a = ap.parse_args()
    if a.calibrate:
        sents = []
        for p in a.files: sents += load(p, 40000)
        print(json.dumps(cut.calibrate(sents, random.Random(0), sample=40000)))
        sys.exit()
    src, dst = a.files
    norm_nt = None
    if a.no_half: HALF_ON = False
    if not a.no_notation:
        import notation; norm_nt = notation.Normalizer()
    k, n = (int(x) for x in a.part.split("/")) if a.part else (0, 1)
    ns = nd = fail = nalt = nw = nrev = 0
    def words_of(text):
        try: return ojt_words(text, chain=True)
        except Exception: return None
    def flush(docs):
        """docs = [(doc, [(半角前の文, v3 の読み or None, 語の列 or None), ...])]。読みの直しをまとめてかけて書き出す。"""
        global ns, nd, fail, nalt, nw, nrev, nfix, ndrop, nuni
        items = [(t, w) for _, ss in docs for t, r, w in ss if w]
        fixes = fixer.fix_words(items) if fixer else [({}, False)] * len(items)
        k = 0
        for doc, ss in docs:
            sents, cj = [], []
            for text, r, w in ss:
                res = None
                if w:
                    ov, drop = fixes[k]; k += 1
                    w = [list(x) for x in w]
                    for wi, x in enumerate(w):
                        if wi in ov: x[1] = ov[wi]; nfix += 1
                        elif (x[0], x[1]) in policy: x[1] = policy[(x[0], x[1])]; nfix += 1
                        if (x[1], x[0]) in unify: x[0] = unify[(x[1], x[0])]; nuni += 1
                    ndrop += drop
                    res = None if drop else convert(text, r, w)
                    if res and res[2].get("x") and not a.keep_unread: res = None     # 読みの無い語がある文(1 万文に数個)は文脈だけに使う
                if res is None:
                    fail += bool(r); sents.append([half(text), None]); cj.append(None)    # 文脈にだけ使う文も半角にそろえる
                else:
                    sents.append([res[0], res[1]]); cj.append(res[2]); ns += 1
                    nalt += len(res[2].get("alt", {})); nw += sum(1 for x in res[1].split("|") if x)
            doc["sents"], doc["cj"] = sents, cj
            o.write(json.dumps(doc, ensure_ascii=False) + "\n"); nd += 1
    nfix = ndrop = nuni = 0
    policy, unify, fixer = {}, {}, None
    if not a.no_fix:
        here = os.path.dirname(os.path.abspath(__file__))
        policy = {(x["surf"], x["ojt"]): x["claude"] for x in json.load(open(os.path.join(here, "reading_policy.json"), encoding="utf-8")) if x["human"] == "b"}
        unify = {(x["read"], x["from"]): x["to"] for x in json.load(open(os.path.join(here, "unify_pairs.json"), encoding="utf-8"))}
        if a.word_reader:
            from word_fix import WordFixer
            fixer = WordFixer(a.word_reader, threads=a.threads)
    with gzip.open(src, "rt", encoding="utf-8") as f, gzip.open(dst, "wt", encoding="utf-8", compresslevel=5) as o:
        buf = []
        for li, line in enumerate(f):
            if li % n != k: continue
            doc = json.loads(line); ss = []
            for s, r in doc["sents"]:
                text = s.replace("|", "")
                orig = text; w = None
                if r:
                    r = r.replace("|", "")
                    if norm_nt: text = norm_nt.normalize(text)            # 表記の方針表でそろえる(読みは変わらない)
                    w = words_of(text)
                    if w and text != orig and norm_nt.risky:
                        # 漢字・カタカナに寄せたせいで読みが変わったら、元の文に戻す(ひらがなに寄せた場合は新しい読みのほうが確か)
                        w0 = words_of(orig)
                        if not w0 or "".join(x[1] for x in w0) != "".join(x[1] for x in w): w, text = w0, orig; nrev += 1
                elif norm_nt: text = norm_nt.normalize(text)
                ss.append((text, r, w))
            buf.append((doc, ss))
            if len(buf) >= 200: flush(buf); buf = []
            if a.max_sents and ns >= a.max_sents: break
        flush(buf)
    print(json.dumps({"docs": nd, "sents": ns, "failed": fail, "words": nw, "alt": nalt, "notation_reverted": nrev,
                      "reading_fixed": nfix, "dropped_by_rule": ndrop, "unified": nuni}), file=sys.stderr)

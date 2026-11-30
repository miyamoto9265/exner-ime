"""OpenJTalk の語ごとの読みに、少数の語の読み分けモデルと規則を当てて直す(Cajal の読み付け用)。

  from word_fix import WordFixer
  fx = WordFixer("word_reader.pt")            # HF runs/reader-word20/word_reader.pt
  for words, notes in fx.fix(["ご希望の方はご連絡ください。"]):
      # words = [(表記, 読み), ...]  ojt_words と同じ形で、直した語だけ読みが変わる
      # notes = [(語の番号, 種類, 元の読み, 新しい読み, 確信)]  種類: model / rule / drop
  「drop」は読みを決められないので、その文を学習に使わない方がよいという印。

直す対象(2026-11-11 の実測で効き目のあった範囲だけ):
- モデル: 方(ほう→かた)、行っ(いっ→おこなっ)、所(しょ→じょ)、家(か→け)。確信が TH 未満なら OpenJTalk のまま。
- 規則: 筋(すじ)が漢字に挟まれる・続くときは きん。情報筋・贔屓筋・堺筋 などの決まった語は すじ のまま。判断できない並びは drop。
町・村(まち/ちょう、むら/そん)は直さない(ユーザー決定: 自治体はどちらの読みも許す)。
"""
import os, sys, re, torch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from transformers import AutoTokenizer
from reader_train import Reader
from ojt_reading import ojt_words

CANDS = {("方", "ほう"): ["ほう", "かた"], ("行っ", "いっ"): ["いっ", "おこなっ"], ("所", "しょ"): ["しょ", "じょ"], ("家", "か"): ["か", "け"]}
TH = 0.7
K = re.compile(r"[一-鿿々]")
SUJI_PREV = {"情報", "贔屓", "輸出", "輸入", "仕手", "投機", "実需", "観測", "消息", "関係", "政府", "外交", "堺", "御堂", "天神橋", "参道", "往還", "商店"}
KIN_NEXT = {"肥大", "疲労", "形質", "分化", "特異", "疾患", "組織", "線維", "繊維", "腱", "力", "肉", "量", "萎縮", "収縮", "細胞", "電図", "ジストロフィー", "スラッキング"}
KIN_PREV_END = ("頭", "骨", "格", "立", "底", "抗", "室", "角", "情", "転", "斜", "直", "括約", "平滑", "心", "胸", "腹", "背", "殿", "腰", "内", "外", "伸", "屈")

def suji_rule(prev, nxt):
    """筋(すじ)の扱い: "きん" / None(そのまま) / "drop"。"""
    if prev in SUJI_PREV: return None
    if nxt in KIN_NEXT or (prev and prev.endswith(KIN_PREV_END) and K.fullmatch(prev[-1])): return "きん"
    if (prev and K.fullmatch(prev[-1])) or (nxt and K.fullmatch(nxt[0])): return "drop"
    return None

class WordFixer:
    def __init__(self, weights, base="sbintuitions/modernbert-ja-130m", threads=4):
        torch.set_num_threads(threads)
        self.tok = AutoTokenizer.from_pretrained(base); self.m = Reader(base)
        self.m.load_state_dict(torch.load(weights, map_location="cpu")); self.m.eval()
    def fix_words(self, items, bs=64):
        """items = [(文, [(表記, 読み, ...), ...])](ojt_words の結果をそのまま渡す)。
        文ごとに ({語の番号: 新しい読み}, drop) を返す。build_data.py から使う。"""
        out = [({}, False) for _ in items]
        need = []
        for n, (t, w) in enumerate(items):
            ov, drop = {}, False
            for wi, x in enumerate(w):
                s, r = x[0], x[1]
                if s == "筋" and r == "すじ":
                    a = suji_rule(w[wi - 1][0] if wi else "", w[wi + 1][0] if wi + 1 < len(w) else "")
                    if a == "drop": drop = True
                    elif a: ov[wi] = a
            out[n] = (ov, drop)
            if any((x[0], x[1]) in CANDS for x in w): need.append(n)
        for i in range(0, len(need), bs):
            ns = need[i:i + bs]
            batch = [{"text": items[n][0], "surf": [x[0] for x in items[n][1]],
                      "cands": [CANDS.get((x[0], x[1]), [x[1]]) for x in items[n][1]]} for n in ns]
            with torch.no_grad(): keys, scs = self.m(self.tok, batch)
            for (bi, wi), sc in zip(keys, scs):
                p = torch.softmax(sc, 0); k = int(p.argmax())
                if k and float(p[k]) >= TH:
                    x = items[ns[bi]][1][wi]
                    out[ns[bi]][0][wi] = CANDS[(x[0], x[1])][k]
        return out
    def fix(self, texts, bs=64):
        out = []
        for i in range(0, len(texts), bs):
            rows = []
            for t in texts[i:i + bs]:
                try: w = ojt_words(t)
                except Exception: w = None
                rows.append((t, w))
            batch = [{"text": t, "surf": [s for s, _ in w], "cands": [CANDS.get((s, r), [r]) for s, r in w]} for t, w in rows if w]
            pick = {}
            if any(len(c) > 1 for b in batch for c in b["cands"]):
                with torch.no_grad(): keys, scs = self.m(self.tok, batch)
                for (bi, wi), s in zip(keys, scs):
                    p = torch.softmax(s, 0); k = int(p.argmax()); pick[(bi, wi)] = (k, float(p[k]))
            bi = -1
            for t, w in rows:
                if not w: out.append((None, [])); continue
                bi += 1; w = [list(x) for x in w]; notes = []
                for wi, (s, r) in enumerate(w):
                    if (bi, wi) in pick:
                        k, c = pick[(bi, wi)]
                        if k and c >= TH:
                            new = CANDS[(s, r)][k]; notes.append((wi, "model", r, new, round(c, 3))); w[wi][1] = new
                    elif s == "筋" and r == "すじ":
                        a = suji_rule(w[wi - 1][0] if wi else "", w[wi + 1][0] if wi + 1 < len(w) else "")
                        if a == "drop": notes.append((wi, "drop", r, r, 0.0))
                        elif a: notes.append((wi, "rule", r, a, 1.0)); w[wi][1] = a
                out.append(([tuple(x) for x in w], notes))
        return out

if __name__ == "__main__":
    fx = WordFixer(sys.argv[1])
    for (w, n), t in zip(fx.fix(sys.argv[2:]), sys.argv[2:]): print(t, "".join(r for _, r in w) if w else None, n)

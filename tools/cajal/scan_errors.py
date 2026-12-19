"""今のモデルで学習データを変換し、語ごとの外れ率の表を作る（「難しい半分」を選ぶための材料）。

  python tools/cajal/scan_errors.py MODEL/ema.pt DATA.jsonl.gz OUT.json [--part K/N] [--max-reading 20]

- DATA は build_data.py の出力（文ごとに 語|語 と よみ|よみ）。読みの無い文は飛ばす。
- 各文を読み 20 字以内の断片に前から切り（語の切れ目で）、前 2 文 + 文のそこまでを文脈に 1 位を出す。
- 予測は表記の方針（notation.py）で寄せ、NFKC のうえ正解と文字単位で突き合わせ、語ごとに 当たり/外れ を数える。
- 出力: {"n_ex", "exact", "words": {"よみ\t表記": [回数, 外れ]}, "conf": {"よみ\t表記\t出した表記": 回数}}
  途中でも一定間隔で書き出す（.part に済んだ文書数を残し、止まっても続きから）。
"""
import argparse, collections, difflib, gzip, json, os, sys, time, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "src"))

nf = lambda s: unicodedata.normalize("NFKC", s)


def chunks(doc, max_reading, ctx_chars):
    S = doc["sents"]
    for i, (s, r) in enumerate(S):
        if not r:
            continue
        sw, rw = s.split("|"), r.split("|")
        if len(sw) != len(rw):
            continue
        prev = "".join(x[0].replace("|", "") for x in S[max(0, i - 2):i])
        j = 0
        while j < len(sw):
            k, n = j, 0
            while k < len(sw) and (k == j or n + len(rw[k]) <= max_reading):
                n += len(rw[k]); k += 1
            if 0 < n <= max_reading:
                yield ((prev + "".join(sw[:j]))[-ctx_chars:] if ctx_chars else "", sw[j:k], rw[j:k])
            j = k


def judge(sw, rw, pred, words, conf):
    """語ごとの 当たり/外れ を足す。全体が合えば True。"""
    g = "".join(sw)
    G, P = nf(g), nf(pred)
    if G == P:
        for a, b in zip(sw, rw):
            words[b + "\t" + a][0] += 1
        return True
    if len(G) != len(g):  # NFKC で長さが変わる文は位置が取れないので数えない
        return None
    ops = [o for o in difflib.SequenceMatcher(None, G, P, autojunk=False).get_opcodes() if o[0] != "equal"]
    pos = 0
    for a, b in zip(sw, rw):
        lo, hi = pos, pos + len(a)
        pos = hi
        w = words[b + "\t" + a]
        w[0] += 1
        hit = [o for o in ops if o[1] < hi and max(o[2], o[1] + 1) > lo]
        if not hit:
            continue
        w[1] += 1
        # 出した表記: 外れた区間を語の範囲まで広げて切り出す（対応が取れる範囲で）
        i1, i2 = min(lo, hit[0][1]), max(hi, hit[-1][2])
        j1 = hit[0][3] - (hit[0][1] - i1)
        j2 = hit[-1][4] + (i2 - hit[-1][2])
        if i1 == lo and i2 == hi and 0 <= j1 <= j2 <= len(P):
            conf[b + "\t" + a + "\t" + P[j1:j2]] += 1
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model"); ap.add_argument("data"); ap.add_argument("out")
    ap.add_argument("--part", default="0/1")
    ap.add_argument("--max-reading", type=int, default=20)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--max-docs", type=int, default=0)
    ap.add_argument("--heads", help="補正の頭(heads-C*.pkl)を足して変換する")
    ap.add_argument("--head-alpha", type=float, default=0.25)
    ap.add_argument("--head-keep-mass", action="store_true", help="頭の語の辺の点の logsumexp を保つ(かな書きとの勝ち負けを動かさない)")
    a = ap.parse_args()
    import torch
    torch.set_num_threads(1)
    from train_werni import Converter
    from notation import Normalizer
    c = Converter(a.model, heads=a.heads, head_alpha=a.head_alpha, head_keep_mass=a.head_keep_mass)
    norm = Normalizer()
    K, N = map(int, a.part.split("/"))
    words = collections.defaultdict(lambda: [0, 0])
    conf = collections.Counter()
    st = {"docs": 0, "n_ex": 0, "exact": 0, "skip": 0}
    if os.path.exists(a.out):
        d = json.load(open(a.out, encoding="utf-8"))
        st = d["st"]; conf.update(d["conf"])
        for k, v in d["words"].items():
            words[k] = v

    def save():
        tmp = a.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"st": st, "words": words, "conf": conf}, f, ensure_ascii=False)
        os.replace(tmp, a.out)

    def run(part):
        try:
            with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16, enabled=c.dev == "cuda"):
                return c.decode_batch([x[3] for x in part])
        except torch.OutOfMemoryError:  # GPU を他のプロセスと分け合うので、あふれたら半分にしてやり直す
            torch.cuda.empty_cache()
            if len(part) == 1:
                return [[]]
            time.sleep(1)
            h = len(part) // 2
            return run(part[:h]) + run(part[h:])

    def flush(buf):
        buf.sort(key=lambda x: len(x[3]["reading"]))
        for i in range(0, len(buf), a.batch):
            part = buf[i:i + a.batch]
            hyps = run(part)
            for (ctx, sw, rw, ex), hyp in zip(part, hyps):
                pred = hyp[0][1] if hyp else ""
                if nf(pred) != nf("".join(sw)):
                    pred = norm.normalize(pred)
                ok = judge(sw, rw, pred, words, conf)
                if ok is None:
                    st["skip"] += 1
                else:
                    st["n_ex"] += 1; st["exact"] += ok

    buf, t0, seen = [], time.time(), 0
    for ln, line in enumerate(gzip.open(a.data, "rt", encoding="utf-8")):
        if ln % N != K:
            continue
        seen += 1
        if seen <= st["docs"]:
            continue
        for ctx, sw, rw in chunks(json.loads(line), a.max_reading, c.ctx_chars):
            try:
                ex = c.builder.example(ctx, "".join(rw), None)
            except Exception:
                st["skip"] += 1
                continue
            buf.append((ctx, sw, rw, ex))
        if len(buf) >= a.batch * 16:
            flush(buf); buf = []
            st["docs"] = seen
            if seen % 50 < 3:
                save()
                print(f"docs {seen} ex {st['n_ex']} exact {st['exact'] / max(1, st['n_ex']):.4f} "
                      f"{st['n_ex'] / (time.time() - t0):.0f} ex/s(this run)", flush=True)
        if a.max_docs and seen >= a.max_docs:
            break
    flush(buf)
    st["docs"] = seen; st["done"] = True
    save()
    print("done", st, flush=True)


if __name__ == "__main__":
    main()

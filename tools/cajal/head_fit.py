"""補正の頭を読みごとに学習し、dev の組の判定で測る。特徴は tools/cajal/head_feats.py の出力(<dir>/train.*、<dir>/dev.*)。
読みごとに、語を同数に重み付けした(class_weight=balanced)ロジスティック回帰を、平均を引いて長さ 1 にした区間のベクトルで学習する。
dev の各例で、組の語の今の点(par)に α×分類器の対数確率を足して選び直し、語を同数にした正解率と自然な頻度の正解率を出す。
出力: <dir>/heads-C<C>.pkl = {"mu": 平均, "heads": 読み → (語の並び, 係数 float16, 切片)}、<dir>/fit-C<C>.txt
使い方: python tools/cajal/head_fit.py <dir> <cnt.pkl> [--C 3] [--workers N]"""
import argparse, collections, json, multiprocessing as mp, pickle, time, warnings
import numpy as np

warnings.filterwarnings("ignore")
G = {}


def fit_one(args):
    from sklearn.linear_model import LogisticRegression
    r, ii, C = args
    X, M = G["X"], G["M"]
    ys = [M[i]["w"] for i in ii]
    clf = LogisticRegression(C=C, max_iter=300, class_weight="balanced").fit(G["norm"](X[ii]), ys)
    return r, (clf.classes_.tolist(), clf.coef_.astype(np.float16), clf.intercept_.astype(np.float32))


def logp(head, x):
    cls, W, b = head
    z = W.astype(np.float32) @ x + b
    if len(cls) == 2:  # 2 値のときは 1 本の係数で、正の側が cls[1]
        z = np.array([0.0, z[0]])
    z = z - z.max()
    return dict(zip(cls, z - np.log(np.exp(z).sum())))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir"); ap.add_argument("cnt")
    ap.add_argument("--C", type=float, default=3.0); ap.add_argument("--workers", type=int, default=mp.cpu_count())
    ap.add_argument("--heads", help="学習済みの heads-C*.pkl で dev だけ測る(train の特徴は読まない)")
    a = ap.parse_args()
    t0 = time.time()
    Xd = np.load(f"{a.dir}/dev.raw.npy"); Md = json.load(open(f"{a.dir}/dev.meta.json"))
    cnt = pickle.load(open(a.cnt, "rb"))
    if a.heads:
        d = pickle.load(open(a.heads, "rb")); mu, heads = d["mu"], d["heads"]; Mt, byr = [], {}
    else:
        Xt = np.load(f"{a.dir}/train.raw.npy"); Mt = json.load(open(f"{a.dir}/train.meta.json"))
        mu = Xt[:50000].astype(np.float32).mean(0)

    def norm(X):
        X = X.astype(np.float32) - mu
        return X / (np.linalg.norm(X, axis=-1, keepdims=True) + 1e-6)
    if not a.heads:
        G.update(X=Xt, M=Mt, norm=norm)
        byr = collections.defaultdict(list)
        for i, m in enumerate(Mt):
            byr[m["r"]].append(i)
        jobs = [(r, ii, a.C) for r, ii in byr.items() if len({Mt[i]["w"] for i in ii}) >= 2]
        jobs.sort(key=lambda j: -len(j[1]))  # 大きい読みから始める
        heads = {}
        with mp.get_context("fork").Pool(a.workers) as pool:
            for n, (r, h) in enumerate(pool.imap_unordered(fit_one, jobs, chunksize=1), 1):
                heads[r] = h
                if n % 200 == 0:
                    print(f"分類器 {n}/{len(jobs)} {time.time() - t0:.0f} 秒", flush=True)
    tag = f"C{a.C:g}" + ("-eval" if a.heads else "")
    out = open(f"{a.dir}/fit-{tag}.txt", "w", encoding="utf-8")

    def say(s):
        print(s, flush=True); out.write(s + "\n")
    say(f"学習: 例 {len(Mt)}、読み {len(byr)}、分類器 {len(heads)}、{time.time() - t0:.0f} 秒")
    rows = []
    for i, m in enumerate(Md):
        ws = list(m["cs"]); g = ws.index(m["w"])
        par = np.array([m["cs"][w] for w in ws])
        h = heads.get(m["r"])
        lp = logp(h, norm(Xd[i])) if h else {}
        has = bool(h) and all(w in lp for w in ws)
        # 変換(train_werni.Converter の heads)と同じく、頭が組の語を全部知っているときだけ log(K p) を足す
        pb = np.array([lp[w] + np.log(len(h[0])) for w in ws]) if has else np.zeros(len(ws))
        pri = np.array([np.log(cnt.get((m["r"], w), 0) + 1.0) for w in ws])
        rows.append(dict(r=m["r"], w=m["w"], g=g, par=par, pb=pb, pri=pri, has=has, rare=pri[g] < pri.max()))
    nd = collections.Counter((x["r"], x["w"]) for x in rows)
    wn = np.array([cnt.get((x["r"], x["w"]), 1) / nd[(x["r"], x["w"])] for x in rows])
    rare = np.array([x["rare"] for x in rows]); has = np.array([x["has"] for x in rows])
    keys = sorted(nd); byk = collections.defaultdict(list)
    for i, x in enumerate(rows):
        byk[(x["r"], x["w"])].append(i)
    rng = np.random.default_rng(0)

    def acc(fn):
        return np.array([int(fn(x).argmax() == x["g"]) for x in rows])

    def ci(b0, b1, w):
        d = []
        for _ in range(500):
            ks = rng.integers(0, len(keys), len(keys)); ii = np.concatenate([byk[keys[k]] for k in ks])
            d.append(100 * ((w[ii] * (b1[ii] - b0[ii])).sum() / w[ii].sum()))
        return f"{np.mean(d):+.2f} [{np.percentile(d, 2.5):+.2f}, {np.percentile(d, 97.5):+.2f}]"
    one = np.ones(len(rows))
    b0 = acc(lambda x: x["par"])
    say(f"dev の判定 {len(rows)} 例・{len(keys)} 語（分類器あり {has.mean() * 100:.0f}%）、今の採点: "
        f"同数 {100 * b0.mean():.2f} 自然 {100 * (wn * b0).sum() / wn.sum():.3f} 少ない側 {100 * b0[rare].mean():.2f} 多い側 {100 * b0[~rare].mean():.2f}")
    res = {}
    for name, fn in [("寄りを 0.3 弱める", lambda x: x["par"] - 0.3 * x["pri"]),
                     ("+ 分類器 ×0.25", lambda x: x["par"] + 0.25 * x["pb"]), ("+ 分類器 ×0.5", lambda x: x["par"] + 0.5 * x["pb"]),
                     ("+ 分類器 ×1", lambda x: x["par"] + x["pb"]), ("+ 分類器 ×2", lambda x: x["par"] + 2 * x["pb"]),
                     ("+ 分類器 ×1、寄りを 0.3 強める", lambda x: x["par"] + x["pb"] + 0.3 * x["pri"]),
                     ("+ 分類器 ×0.5、寄りを 0.3 強める", lambda x: x["par"] + 0.5 * x["pb"] + 0.3 * x["pri"])]:
        b1 = acc(fn)
        res[name] = {"eq": 100 * b1.mean(), "nat": 100 * (wn * b1).sum() / wn.sum()}
        say(f"{name:28s} 同数 {100 * b1.mean():.2f} ({ci(b0, b1, one)}) | 自然 {100 * (wn * b1).sum() / wn.sum():.3f} ({ci(b0, b1, wn)}) | "
            f"少ない側 {100 * b1[rare].mean():.2f} 多い側 {100 * b1[~rare].mean():.2f} | 直す {int(((b0 == 0) & (b1 == 1)).sum())} 壊す {int(((b0 == 1) & (b1 == 0)).sum())}")
    if not a.heads:
        pickle.dump({"mu": mu.astype(np.float32), "heads": heads}, open(f"{a.dir}/heads-C{a.C:g}.pkl", "wb"))
    json.dump({"base": {"eq": 100 * b0.mean(), "nat": 100 * (wn * b0).sum() / wn.sum()}, **res},
              open(f"{a.dir}/fit-{tag}.json", "w"), ensure_ascii=False, indent=1)
    say(f"終わり {time.time() - t0:.0f} 秒")


if __name__ == "__main__":
    main()

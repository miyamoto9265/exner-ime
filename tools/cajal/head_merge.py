"""head_mine.py のファイルごとの出力をまとめ、(読み, 語) ごとに最大 CAP 例に引き直して head_feats.py の入力を作る。
ファイルごとの貯水池は、そのファイルでの出現数に比例する重みで引き直す。同じ (文脈, 読み, 位置, 語) は 1 回だけ。
出力: <out>.pkl = {"recs": [...], "want": 読み → 語の集合}、<out>-cnt.pkl = (読み, 語) → 全ファイルでの出現数
使い方: python tools/cajal/head_merge.py <dict.json> <cap> <out の頭> <part.pkl>..."""
import collections, heapq, os, pickle, random, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from head_mine import load_want  # noqa: E402


def main():
    dic, cap, out, parts = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4:]
    rnd = random.Random(0)
    # 重み付きの非復元抽出(Efraimidis–Spirakis)をファイルごとに流しながら行い、(読み, 語) ごとに鍵の大きい CAP 例だけを持つ
    top, cnt = collections.defaultdict(list), collections.Counter()
    for f in parts:
        o, c = pickle.load(open(f, "rb"))
        cnt.update(c)
        for k, v in o.items():
            w, H = c[k] / len(v), top[k]
            have = {r for _, r in H}
            for r in v:
                if r in have:
                    continue
                key = rnd.random() ** (1.0 / w)
                if len(H) < cap:
                    heapq.heappush(H, (key, r)); have.add(r)
                elif key > H[0][0]:
                    have.discard(heapq.heapreplace(H, (key, r))[1]); have.add(r)
        del o
    recs = [r for k in sorted(top) for _, r in top[k]]
    rnd.shuffle(recs)
    want = load_want(dic)
    pickle.dump({"recs": recs, "want": dict(want)}, open(out + ".pkl", "wb"))
    pickle.dump(dict(cnt), open(out + "-cnt.pkl", "wb"))
    short = collections.Counter("0" if n == 0 else "1-15" if n < 16 else "16-63" if n < 64 else "64-255" if n < cap else f"{cap}+"
                                for n in (min(cnt.get((r, w), 0), cap) for r, ws in want.items() for w in ws))
    print("語", len(top), "例", len(recs), "出現", sum(cnt.values()), "辞書の語の用例数の分布", dict(short), flush=True)


if __name__ == "__main__":
    main()

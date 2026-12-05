"""学習ファイルを取り寄せる順を決める(全ファイルがそろう前に学習を始めるため)。

train_werni.py の Stream.__iter__ と同じ規則(ワーカー w は名前順の paths[w::nw] を受け持ち、周回ごとに
Random(seed*1000+w+500) で並べ替え、再開位置 (周回, 順番, 行) までは読み飛ばす)で、各ワーカーがこれから読む
ファイルの並びを作り、「全ワーカーの今のファイル → 全ワーカーの次のファイル → ...」の順に並べて出す。
1 行目から FIRST 行目(= ワーカー数)までがそろえば学習を始められる。

  python data_order.py names.txt NW SEED [pos.json | train_state.pt | -] > order.txt
names.txt は学習ファイル名(train-*.jsonl.gz)の一覧。pos は train_werni.py が残す pos.json(または train_state.pt)。
"""
import json, random, sys


def load_pos(path):
    if path in ("-", ""):
        return {}
    if path.endswith(".json"):
        return {int(k): tuple(v) for k, v in json.load(open(path))["pos"].items()}
    import torch
    return {int(k): tuple(v) for k, v in torch.load(path, map_location="cpu", weights_only=False)["pos"].items()}


def worker_queue(names, wid, nw, seed, skip, epochs=3):
    paths = list(names) if len(names) < nw else list(names[wid::nw])
    order_rng = random.Random(seed * 1000 + wid + 500)
    out = []
    for epoch in range(epochs):
        order_rng.shuffle(paths)
        for pi, p in enumerate(paths):
            if (epoch, pi) < tuple(skip[:2]):
                continue
            out.append(p)
    return out


def main():
    names = sorted(n.strip() for n in open(sys.argv[1]) if n.strip())
    nw, seed = int(sys.argv[2]), int(sys.argv[3])
    pos = load_pos(sys.argv[4] if len(sys.argv) > 4 else "-")
    queues = [worker_queue(names, w, nw, seed, pos.get(w, (-1, -1, -1))) for w in range(nw)]
    seen, order = set(), []
    for k in range(max(len(q) for q in queues)):
        for q in queues:
            if k < len(q) and q[k] not in seen:
                seen.add(q[k]); order.append(q[k])
    order += [n for n in names if n not in seen]
    print("\n".join(order))


if __name__ == "__main__":
    main()

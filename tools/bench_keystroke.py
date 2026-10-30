"""打鍵を再生して、ライブ変換の速さとちらつきを測る。

文の読みを 1 文字ずつ打つたびに、それまでの読み全体を変換し直す(いまの方式。打鍵をまたいだ計算の使い回しはしない)。
  - 1 打鍵の時間: p50 / p95 / 最大
  - ちらつき: 前の打鍵で出していた表記の先頭部分(最後の 1 文字を除く)が、次の打鍵で書き換わった割合
  - 最後の打鍵での文正解率
方式は tools/eval_sentence.py と同じ名前(mozc、zenz-small、genmai-90M、gen:<フォルダー> など)。
既定では GPU を使わない(IME は CPU で動くため)。--gpu で GPU を使う。

使い方: python tools/bench_keystroke.py <データ> --systems mozc,zenz-v3.2-small [--limit 50] [--gpu]
結果は <データ>.keys.<方式>.<件数>.jsonl に 1 文ずつ書く。
"""
import argparse
import json
import os
import sys
import time

if "--gpu" not in sys.argv:
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eval_sentence import AJIMEE, Systems, load  # noqa: E402
from exner import local_lm  # noqa: E402


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data", nargs="?", default=AJIMEE)
    ap.add_argument("--systems", default="mozc")
    ap.add_argument("--model-dir", default=local_lm.MODEL_DIR)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--gpu", action="store_true")
    args = ap.parse_args()

    items = load(args.data)[:args.limit]
    sysobj = Systems(args.model_dir, 2.0)
    print(f"データ {args.data}: {len(items)} 文 ({'GPU' if args.gpu else 'CPU'})")
    for system in args.systems.split(","):
        tag = system.replace(":", "_").replace("/", "_").replace("\\", "_")
        cache = f"{args.data}.keys.{tag}.{'gpu' if args.gpu else 'cpu'}.{len(items)}.jsonl"
        done = []
        if os.path.exists(cache):
            with open(cache, encoding="utf-8") as f:
                done = [json.loads(line) for line in f]
        sysobj.run(system, "", "てすと")  # 読み込みの時間を測定から外す
        with open(cache, "a", encoding="utf-8") as out:
            for context, reading, refs in items[len(done):]:
                ms, shown, flicker = [], "", 0
                for k in range(1, len(reading) + 1):
                    t = time.perf_counter()
                    hyp, _ = sysobj.run(system, context, reading[:k])
                    ms.append((time.perf_counter() - t) * 1000)
                    if shown and not hyp.startswith(shown[:-1]):
                        flicker += 1
                    shown = hyp
                r = {"ms": ms, "flicker": flicker, "keys": len(reading), "hyp": shown, "ok": shown in refs}
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
                out.flush()
                done.append(r)
        ms = [m for r in done for m in r["ms"]]
        keys = sum(r["keys"] - 1 for r in done)
        print(f"  {system:<18} 1打鍵 p50 {pct(ms, 0.5):5.0f}ms  p95 {pct(ms, 0.95):5.0f}ms  最大 {max(ms):5.0f}ms  "
              f"ちらつき {sum(r['flicker'] for r in done) / max(keys, 1):5.1%}  "
              f"文正解率 {sum(r['ok'] for r in done) / len(done):6.1%}", flush=True)


if __name__ == "__main__":
    main()

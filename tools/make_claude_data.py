"""Claude の Batch API で、学習データに少ない同音語を使った文章を作る(Broca-α の学習データの追加分)。

  targets: 学習データの語の出現数を数え、同音の語があって出現の少ない普通の語(UniDic の普通名詞・形状詞)を選ぶ
  submit : 語を束にして Batch API に出す(モデルに渡すのは語と読みと同音の語だけ。評価データは見せない)
  collect: 結果を受け取り、make_alpha_data.py と同じ検査(読み・ラティス・評価データとの重複)を通して書き出す

使い方: python tools/make_claude_data.py targets [--shards 6] [--out data/alpha-claude]
        python tools/make_claude_data.py submit --limit 100 [--per-request 25] [--passages 2] [--seed 0]
        python tools/make_claude_data.py collect <batch id>
出力: <out>/targets.jsonl、<out>/<batch id>.jsonl(1行1文章。形式は make_alpha_data.py と同じで src は "claude")
"""
import argparse
import collections
import glob
import gzip
import json
import os
import random
import sys
import time
from multiprocessing import Pool

import MeCab
import unidic_lite

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_alpha_data  # noqa: E402
from lattice import LatticeBuilder  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL = "claude-opus-5-5"
PRICE_IN, PRICE_OUT = 2.0, 10.0  # Batch API の USD / 100 万トークン
RARE = 2000  # 数えた範囲でこの回数より少ない語を選ぶ(いちばん多い同音の語は除く)
COMMON_READING = 20  # 読みがこの回数以上出るものだけ選ぶ
SYSTEM = """あなたは日本語かな漢字変換モデルの学習データを書く編集者です。
語ごとに、その語を指定の読みと意味で自然に使った短い文章を書いてください。

- 1 つの文章は 2〜3 文で、指定の語は最後の文に入れる
- 前の文で話題や場面を示し、同音の語ではなくこの語が正しいと文脈からわかるようにする
- 文章ごとに分野や文体を変える(報道、解説、小説、日記、ビジネス文書、会話など)
- 文は句点で終え、読みの紛れる語や算用数字、英字、箇条書き、引用符は避ける
- 実在の文章を写さず、自分で書く
- 語が普通の文章で使われないときは、passages を空にする"""
SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"word": {"type": "string"}, "passages": {"type": "array", "items": {"type": "string"}}},
                "required": ["word", "passages"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def count_shard(path):
    words, readings = collections.Counter(), collections.Counter()
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            for s, r in json.loads(line)["sents"]:
                if r and "|" in r:
                    ss, rs = s.split("|"), r.split("|")
                    if len(ss) == len(rs):
                        words.update(ss)
                        readings.update(rs)
    return words, readings


def has_kanji(s):
    return any("一" <= c <= "鿿" for c in s)


def is_common_word(tagger, word):
    """UniDic で 1 語になり、普通名詞か形状詞であること(人名や活用の途中を除く)。"""
    lines = [x for x in tagger.parse(word).splitlines() if x != "EOS"]
    if len(lines) != 1:
        return False
    return lines[0].split("\t")[4].startswith(("名詞-普通名詞", "形状詞"))


def targets(args):
    paths = sorted(glob.glob(os.path.join(args.data, "train-*.jsonl.gz")))
    step = max(1, len(paths) // args.shards)
    words, readings = collections.Counter(), collections.Counter()
    with Pool(args.shards) as pool:
        for w, r in pool.imap_unordered(count_shard, paths[::step][:args.shards]):
            words.update(w)
            readings.update(r)
    print("語", len(words), "読み", len(readings), flush=True)
    lat = LatticeBuilder()
    tagger = MeCab.Tagger("-d " + unidic_lite.DICDIR.replace("\\", "\\\\") + " -r " + os.devnull)
    n = 0
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "targets.jsonl"), "w", encoding="utf-8") as f:
        for reading, count in readings.most_common():
            if count < COMMON_READING or not 2 <= len(reading) <= 10:
                continue
            surfaces = {w for s, e, w, _ in lat.build(reading) if s == 0 and e == len(reading) and has_kanji(w)}
            if len(surfaces) < 2:
                continue
            rivals = sorted(surfaces, key=lambda w: -words[w])
            for w in rivals:
                if w != rivals[0] and words[w] < RARE and words[rivals[0]] >= COMMON_READING \
                        and is_common_word(tagger, w):
                    rec = {"word": w, "reading": reading, "count": words[w], "rivals": [x for x in rivals if x != w][:3]}
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    n += 1
    print("候補", n, flush=True)


def submit(args):
    import anthropic
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    items = [json.loads(x) for x in open(os.path.join(args.out, "targets.jsonl"), encoding="utf-8")]
    random.Random(args.seed).shuffle(items)
    items = items[:args.limit] if args.limit else items
    requests = []
    for i in range(0, len(items), args.per_request):
        lines = [f"{x['word']}(読み: {x['reading']}、同音の語: {'、'.join(x['rivals'])})" for x in items[i:i + args.per_request]]
        prompt = f"次の語について、それぞれ {args.passages} 個の文章を書いてください。\n" + "\n".join(lines)
        requests.append(Request(custom_id=f"r{i}", params=MessageCreateParamsNonStreaming(
            model=MODEL, max_tokens=16000, system=SYSTEM, messages=[{"role": "user", "content": prompt}],
            output_config={"effort": args.effort, "format": {"type": "json_schema", "schema": SCHEMA}})))
    batch = anthropic.Anthropic().messages.batches.create(requests=requests)
    print(batch.id, "語", len(items), "リクエスト", len(requests), flush=True)
    with open(os.path.join(args.out, "batches.log"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": batch.id, "words": len(items), "seed": args.seed, "effort": args.effort}) + "\n")


def collect(args):
    import anthropic

    client = anthropic.Anthropic()
    while True:
        batch = client.messages.batches.retrieve(args.batch)
        if batch.processing_status == "ended":
            break
        print(batch.processing_status, batch.request_counts.processing, flush=True)
        time.sleep(60)
    print(batch.request_counts, flush=True)
    tokens_in = tokens_out = 0
    passages = []
    skipped = words = 0
    for res in client.messages.batches.results(args.batch):
        if res.result.type != "succeeded":
            print(res.custom_id, res.result.type, flush=True)
            continue
        msg = res.result.message
        tokens_in += msg.usage.input_tokens
        tokens_out += msg.usage.output_tokens
        if msg.stop_reason != "end_turn":
            print(res.custom_id, msg.stop_reason, flush=True)
            continue
        text = next(b.text for b in msg.content if b.type == "text")
        for item in json.loads(text)["items"]:
            words += 1
            skipped += not item["passages"]
            passages.extend((item["word"], p) for p in item["passages"])
    cost = (tokens_in * PRICE_IN + tokens_out * PRICE_OUT) / 1e6
    print(f"語 {words}(見送り {skipped})、文章 {len(passages)}、入力 {tokens_in}、出力 {tokens_out}、{cost:.3f} USD", flush=True)

    banned = set()
    for t in make_alpha_data.eval_texts():
        banned |= make_alpha_data.ngrams(t)
    make_alpha_data._init(banned)
    total = collections.Counter()
    hit = n = 0
    with open(os.path.join(args.out, args.batch + ".jsonl"), "w", encoding="utf-8") as f:
        for k, (word, p) in enumerate(passages):
            rec, stats = make_alpha_data.work(("claude", f"claude-{args.batch}-{k}", p))
            total.update(stats)
            if not rec:
                continue
            doc = rec[1]  # 合成の文は評価に混ぜないので、すべて学習に使う
            n += 1
            hit += any(r and word in s.replace("|", "") for s, r in doc["sents"])
            f.write(json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n")
    print("検査", dict(total), f"残った文章 {n}、語が正解の文に入っている文章 {hit}", flush=True)
    if total["ok"]:
        print(f"正解に使える文 1 つあたり {cost / total['ok'] * 100:.3f} セント", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(ROOT, "data", "alpha"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "alpha-claude"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("targets")
    p.add_argument("--shards", type=int, default=6)
    p.set_defaults(fn=targets)
    p = sub.add_parser("submit")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--per-request", type=int, default=25)
    p.add_argument("--passages", type=int, default=2)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--effort", default="low")
    p.set_defaults(fn=submit)
    p = sub.add_parser("collect")
    p.add_argument("batch")
    p.set_defaults(fn=collect)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()

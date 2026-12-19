"""同音異義語の誤用の修正一覧を Cajal のシャードに当てる。

使い方:
    python tools/cajal/apply_misuse.py 修正一覧.jsonl.gz 入力.jsonl.gz 出力.jsonl.gz

修正一覧の 1 行: {"sh": "train-0082", "doc": "<文書 id>", "si": 文の番号, "ti": 語の番号,
                  "from": "元の語", "to": "直す先の語"}
- 入力のシャード名（ファイル名の先頭、例 train-0082）と sh が一致する行だけを使う。
- 文書 id・文の番号・語の番号で語を探し、その語が from と一致するときだけ to に置き換える。
  読み・語の数・切り方・ほかの項目（文節の頭など）は変えない。
- 当てた件数、元の語が一致しなかった件数、文書・文・語が見つからなかった件数を標準エラーに出す。
"""
import gzip
import json
import os
import sys
from collections import defaultdict


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    fix_path, src, dst = sys.argv[1:]
    sh = os.path.basename(src).split(".")[0]
    fixes = defaultdict(list)
    with gzip.open(fix_path, "rt", encoding="utf-8") as f:
        for line in f:
            x = json.loads(line)
            if x.get("sh") == sh:
                fixes[x["doc"]].append(x)
    n_fix = sum(len(v) for v in fixes.values())
    applied = mismatch = missing = 0
    seen = set()
    with gzip.open(src, "rt", encoding="utf-8") as f, gzip.open(dst, "wt", encoding="utf-8", compresslevel=5) as o:
        for line in f:
            d = json.loads(line)
            fs = fixes.get(d.get("doc"))
            if fs:
                seen.add(d.get("doc"))
                sents = d["sents"]
                for x in fs:
                    si, ti = x["si"], x["ti"]
                    if si >= len(sents) or sents[si][1] is None:
                        missing += 1; continue
                    ws = sents[si][0].split("|")
                    if ti >= len(ws):
                        missing += 1; continue
                    if ws[ti] != x["from"]:
                        mismatch += 1; continue
                    ws[ti] = x["to"]
                    s = list(sents[si]); s[0] = "|".join(ws); sents[si] = s
                    applied += 1
                line = json.dumps(d, ensure_ascii=False) + "\n"
            o.write(line if line.endswith("\n") else line + "\n")
    missing += sum(len(v) for k, v in fixes.items() if k not in seen)
    print(json.dumps({"shard": sh, "fixes": n_fix, "applied": applied, "from_mismatch": mismatch, "not_found": missing},
                     ensure_ascii=False), file=sys.stderr)


if __name__ == "__main__":
    main()

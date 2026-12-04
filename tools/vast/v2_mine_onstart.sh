#!/bin/bash
# vast.ai onstart script (CPU only): mine the pair sentences that the 90 Cajal shards lack, for v2-cj1-10m.
#   0. Check first that the reading step here gives the PC's output: tools/make_alpha_data.py (v3, 826e4e1) on the first
#      $CHECK_DOCS docs of the raw Dejerine v3 train-00084 must match HF cajal-v1fix-in/train-0082 (made on the PC).
#      A mismatch over 0.1% of the docs stops here ($OUT-logs/MINE-MISMATCH).
#   1. tools/cajal/mine_driver.py → mine_select.py: sentences whose MeCab reading has a reading that cajal-v2/plan.json
#      lacks ("short"), with the 2 sentences before them, as small docs. First the unused Dejerine v3 documents
#      (HF dejerine-v3-pool-rest/), then the raw FineWeb-2 (HuggingFaceFW/fineweb-2 data/jpn_Jpan/train, one file at a
#      time) until every reading has 1.5 x what it lacks. Sentences with a 13-gram of the evaluation data (the keys
#      Dejerine v3 used, HF code/eval-13grams-v3.txt.gz) are left out. Exact duplicate small docs are dropped.
#   2. Reading step (make_alpha_data v3, same options as the PC) and Cajal step (cajal_shard.py of
#      code/cajal-build-v1fix.tar.gz), in parts run side by side.
#   3. pair_boost.py count → topup (rate min(2, lacking / found) per lacking reading) → build 30 files
#      train-m000..m029 → HF cajal-v2/ (each of 30 training workers then reads 3 Cajal + 1 b + 1 m file).
# Code bundle: HF code/v2-mine.tar.gz (tools/ and src/exner at 826e4e1 for the reading step, tools/cajal/{mine_driver,
# mine_select,pair_boost}.py, homophone_dict_v1.4.json). Mozc dictionary: HF code/mozc-dict-v3.tar.gz (the PC's --mozc-dir).
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
OUT=${OUT:-cajal-v2}
ALPHA_ARGS=${ALPHA_ARGS:---split train --no-decontam --kana-aux --p-alt 0.3 --seed 0}
CHECK_DOCS=${CHECK_DOCS:-2000}
PARTS=${PARTS:-400}
HF_MAX=${HF_MAX:-0}          # FineWeb-2 のファイルを掘る数の上限(0 で全部)
NEED_FACTOR=${NEED_FACTOR:-1.5}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
NPROC=$(nproc)  # OMP_NUM_THREADS=1 を export した後の nproc は 1 を返すので、先に数えておく
echo "[mine] $(date -u) start; $NPROC cores; $(free -g | awk '/Mem/{print $2}') GB RAM"
logup() { cp $W/onstart.log $W/up.log; hf upload "$REPO" $W/up.log "$OUT-logs/mine.log" --repo-type dataset -q >/dev/null 2>&1; }
fail() { echo "[mine] $(date -u) FAILED: $1"; logup; echo x > $W/f; hf upload "$REPO" $W/f "$OUT-logs/MINE-${2:-FAILED}" --repo-type dataset -q; sleep infinity; }
apt-get update -qq && apt-get install -y -qq build-essential cmake >/dev/null 2>&1
pip install -q -U "huggingface_hub[hf_xet]"
pip install -q --extra-index-url https://download.pytorch.org/whl/cpu torch==2.12.0 || fail pip
pip install -q pyopenjtalk-plus==0.4.1.post10 transformers==5.9.0 tokenizers==0.22.2 mecab==0.996.15 unidic-lite==1.0.8 \
  numpy==2.3.4 sentencepiece==0.2.1 safetensors==0.7.0 onnxruntime==1.20.1 pyarrow pyahocorasick ${MOZCPY:-mozcpy==0.3.0} || fail pip
hf download "$REPO" --repo-type dataset --local-dir $W/hf -q --include "code/v2-mine.tar.gz" --include "code/mozc-dict-v3.tar.gz" \
  --include "code/cajal-build-v1fix.tar.gz" --include "code/eval-13grams-v3.txt.gz" --include "$OUT/plan.json" --include "$OUT/counts.json" --include "dejerine-v3-pool-rest/*" \
  --include "dejerine-v3-raw/train-00084*" --include "cajal-v1fix-in/train-0082.jsonl.gz" || fail download
python -c "from huggingface_hub import snapshot_download as s; s('sbintuitions/modernbert-ja-130m')" || fail modernbert
for b in v2-mine mozc-dict-v3 cajal-build-v1fix; do mkdir -p $W/$b && tar -xzf $W/hf/code/$b.tar.gz -C $W/$b || fail "untar $b"; done
M=$W/v2-mine; CB=$W/cajal-build-v1fix/cajal-build-v1fix
f=$(find $W/mozc-dict-v3 -name "dictionary*.txt" | head -1); [ -n "$f" ] || fail "no mozc dictionary"; MOZC=$(dirname "$f")
echo "[mine] mozc dictionary: $MOZC ($(ls $MOZC | wc -l) files)"
export PYTHONUTF8=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false
# CPU が本当に使えるか(1 プロセスと全コアで同じ計算をして速さを比べる)
python - <<'PYEOF'
import os, time
from multiprocessing import Pool
def burn(_):
    t = time.time(); x = 0
    for i in range(20_000_000): x += i * i
    return time.time() - t
one = burn(0); n = os.cpu_count(); t = time.time()
with Pool(n) as p: ts = p.map(burn, range(n * 2))
print(f"[mine] cpu check: 1 proc {one:.2f}s/job; {n} procs {2 * n} jobs in {time.time() - t:.2f}s "
      f"(ideal {2 * one:.2f}s), load {os.getloadavg()}", flush=True)
try: print("[mine] cgroup cpu.max", open("/sys/fs/cgroup/cpu.max").read().strip(), flush=True)
except OSError: pass
el = time.time() - t
# 手元の PC クラスなら 1 プロセス 0.7 秒ほど。ほかの処理と CPU を取り合う機(1 コアが 5 倍遅い機があった)は使わない
open("/workspace/cpu-slow", "w").write("x") if one > 2.0 or el > 4 * 2 * one else None
PYEOF
[ -f $W/cpu-slow ] && { rm -f $W/cpu-slow; fail "CPU too slow on this machine" SLOWCPU; }
# 0. 読み付けが PC と同じになるか(再起動のときは済んでいれば飛ばす)
mkdir -p $W/chk
if [ ! -f $W/chk/ok ]; then
python - $W/hf/dejerine-v3-raw $W/chk/raw.parquet $CHECK_DOCS <<'EOF' || fail check-input
import glob, sys, pyarrow.parquet as pq
f = sorted(glob.glob(sys.argv[1] + "/*.parquet"))[0]
t = pq.read_table(f).slice(0, int(sys.argv[3])); pq.write_table(t, sys.argv[2]); print("[mine] check docs", t.num_rows, f)
EOF
python $M/tools/make_alpha_data.py --source auto $W/chk/raw.parquet $ALPHA_ARGS --mozc-dir $MOZC --out $W/chk/out --workers $NPROC > $W/chk/log 2>&1 || fail check-run
python - $W/chk/out/train-0000.jsonl.gz $W/hf/cajal-v1fix-in/train-0082.jsonl.gz <<'EOF' || fail "reading step differs from the PC" MISMATCH
import gzip, json, sys
a = {d["doc"]: d for d in map(json.loads, gzip.open(sys.argv[1], "rt", encoding="utf-8"))}
b = {}
for line in gzip.open(sys.argv[2], "rt", encoding="utf-8"):
    d = json.loads(line)
    if d["doc"] in a: b[d["doc"]] = d
    if len(b) == len(a): break
diff = [k for k in a if a[k] != b.get(k)]
print("[mine] check: docs", len(a), "found on PC", len(b), "differing", len(diff), diff[:3])
sys.exit(0 if len(b) >= 0.99 * len(a) and len(diff) <= 0.001 * len(a) else 1)
EOF
echo ok > $W/chk/ok; fi
echo "[mine] $(date -u) reading step matches the PC"; logup
# 1. 抜き出す
( while sleep 600; do logup; done ) & HB=$!
python $M/tools/cajal/mine_driver.py $W/hf/$OUT/plan.json $W/hf/$OUT/counts.json $W/sel --local $W/hf/dejerine-v3-pool-rest/*.parquet \
  --hf-repo HuggingFaceFW/fineweb-2 --hf-dir data/jpn_Jpan/train --hf-max $HF_MAX --ban $W/hf/code/eval-13grams-v3.txt.gz \
  --need-factor $NEED_FACTOR --workers $NPROC || fail select
kill $HB; logup
# 抜き出した小さな文書を PARTS 個に分ける(読み付けと Cajal 段を並べて動かすため)
python - $W/sel $W/parts $PARTS <<'EOF' || fail split
import glob, sys, os, pyarrow as pa, pyarrow.parquet as pq
t = pa.concat_tables([pq.read_table(f) for f in sorted(glob.glob(sys.argv[1] + "/sel-*/*.parquet"))])
seen, keep = set(), []
for i, x in enumerate(t.column("text").to_pylist()):   # まったく同じ小さな文書(定型文など)は 1 つだけ
    if x not in seen: seen.add(x); keep.append(i)
print("[mine] mini docs", t.num_rows, "unique", len(keep)); t = t.take(keep)
n = int(sys.argv[3]); os.makedirs(sys.argv[2], exist_ok=True); step = -(-t.num_rows // n)
for k in range(n):
    s = t.slice(k * step, step)
    if s.num_rows: pq.write_table(s, f"{sys.argv[2]}/part-{k:04d}.parquet")
print("[mine] mini docs", t.num_rows, "chars", sum(t.column("chars").to_pylist()) if "chars" in t.column_names else "?")
EOF
# 2. 読み付け → Cajal 段(部分ごとに 1 プロセス 1 スレッド)
one() {
  k=$1; p=$W/parts/part-$k.parquet
  python $M/tools/make_alpha_data.py --source auto $p $ALPHA_ARGS --mozc-dir $MOZC --out $W/alpha/$k --workers 1 > $W/alpha-$k.log 2>&1 || { echo "[mine] alpha FAILED $k"; return 0; }
  [ -f $W/alpha/$k/train-0000.jsonl.gz ] || return 0
  ( cd $CB && python cajal_shard.py $W/alpha/$k/train-0000.jsonl.gz $W/cajal/part-$k.jsonl.gz > $W/cajal-$k.log 2>&1 ) || echo "[mine] cajal FAILED $k"
}
export -f one; export W M CB MOZC ALPHA_ARGS
mkdir -p $W/alpha $W/cajal
NP=$(python -c "print(max(1, min($NPROC, int($(free -g | awk '/Mem/{print $2}') / 2.6))))"); echo "[mine] $(date -u) reading + Cajal, $NP at once"
ls $W/parts | sed 's/part-\(.*\)\.parquet/\1/' | xargs -P $NP -I{} bash -c 'one {}'
n=$(ls $W/cajal/part-*.jsonl.gz 2>/dev/null | wc -l); na=$(ls $W/alpha/*/train-0000.jsonl.gz 2>/dev/null | wc -l)
echo "[mine] $(date -u) cajal parts $n / reading parts $na / parts $(ls $W/parts | wc -l)"
[ "$n" = "$na" ] && [ "$na" -ge $(( $(ls $W/parts | wc -l) * 9 / 10 )) ] || fail "some parts failed"
logup
# 3. 足りない読みを埋める組の文のファイル
P=$M/tools/cajal/pair_boost.py
python $P count $W/mcounts.json $W/cajal/part-*.jsonl.gz --pairs $M/homophone_dict_v1.4.json 2>/dev/null || fail count
python $P topup $W/hf/$OUT/plan.json $W/mcounts.json $W/plan-m.json || fail topup
python $P build $W/plan-m.json $W/mb $W/cajal/part-*.jsonl.gz --files 30 2> $W/build.log || fail build
D=$W/up/$OUT; mkdir -p $D
for k in $(seq 0 29); do mv $W/mb/boost-$(printf %04d $k).jsonl.gz $D/train-m$(printf %03d $k).jsonl.gz; done
cp $W/mb/BOOST.json $D/BOOST-m.json; cp $W/plan-m.json $W/mcounts.json $D/; cp $W/sel/need.json $D/mine-need.json
python -c "import json; print('[mine] boost', json.load(open('$D/BOOST-m.json'))['stats'])"
for t in 1 2 3 4 5 6; do
  hf upload "$REPO" $W/up "." --repo-type dataset --commit-message "$OUT: mined pair sentences train-m000..m029" -q && break
  echo "[mine] upload failed ($t)"; sleep $((t * 300))
done
echo "[mine] $(date -u) ALL DONE"; logup
echo ok > $W/ok; hf upload "$REPO" $W/ok "$OUT-logs/MINE-DONE" --repo-type dataset -q
sleep infinity

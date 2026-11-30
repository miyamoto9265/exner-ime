#!/bin/bash
# vast.ai onstart script: train Broca from scratch on Dejerine with the same
# settings as Broca (10M examples) (models/alpha-mini), to compare the data.
# First converts the first 10 raw Dejerine shards with make_alpha_data.py.
# EMA is on but does not change training; last.pt holds the plain weights.
# Needs HF_TOKEN (write access to the private dataset repo only) in the vast
# account environment variables. Writes runs/$RUN_NAME/DONE at the end.
# Safe to rerun on a restarted or new instance: skips the conversion when the
# converted data is on disk or in the repo, and resumes from the local or the
# last uploaded checkpoint.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUN=${RUN_NAME:-dejerine-10m-b}
DATA=${DATA_DIR:-dejerine-v2-alpha}
SYNC_MIN=${SYNC_MIN:-30}
# train_alpha.py builds the character list from 200,000 documents of 4 train files; after
# splitting, 4 files hold far fewer, so reuse the list built from the unsplit files.
VOCAB_FROM=${VOCAB_FROM:-runs/dejerine-10m/vocab.json}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start"
apt-get update -qq && apt-get install -y -qq gcc >/dev/null
pip install -q -U "huggingface_hub[hf_xet]"
pip install -q mecab-python3 unidic-lite mozcpy==0.3.0 pyarrow
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/*" --include "dejerine-v2/*" --include "eval/*" --include "$DATA/*" --include "runs/$RUN/*" --include "$VOCAB_FROM" || exit 1
mkdir -p $W/out $W/stage $W/code $W/conv/data/ext
mkdir -p $W/code/tools && cp $W/hf/code/train_alpha.py $W/code/tools/
# Convert the raw Dejerine shards into examples with readings (make_alpha_data.py from the repo, as a tarball)
tar -xzf $W/hf/code/exner-tools.tar.gz -C $W/conv || exit 1
ln -sfn $W/hf/eval/ext/AJIMEE-Bench $W/conv/data/ext/AJIMEE-Bench
ln -sfn $W/hf/eval/homophones $W/conv/data/homophones
ln -sfn $W/hf/eval/fineweb2-test $W/conv/data/fineweb2-test
if [ -f $W/hf/$VOCAB_FROM ]; then
  if [ -f $W/out/vocab.json ] && ! cmp -s $W/out/vocab.json $W/hf/$VOCAB_FROM; then
    echo "[onstart] out/ was trained with another character list, starting over"; rm -rf $W/out $W/stage && mkdir -p $W/out $W/stage
  fi
  cp $W/hf/$VOCAB_FROM $W/out/vocab.json
fi
RESUME=""
if [ ! -f $W/out/train_state.pt ] && [ -f $W/hf/runs/$RUN/train_state.pt ] && [ ! -f $W/hf/runs/$RUN/DONE ]; then
  echo "[onstart] taking the last checkpoint from HF runs/$RUN"; cp $W/hf/runs/$RUN/*.pt $W/hf/runs/$RUN/*.json $W/out/
  cp $W/hf/runs/$RUN/train.log $W/out/ 2>/dev/null
fi
[ -f $W/out/train_state.pt ] && RESUME="--resume" && echo "[onstart] resuming from $W/out"
if [ -f $W/hf/$DATA/stats.json ]; then echo "[onstart] converted data already here, skipping conversion"; else
echo "[onstart] $(date -u) convert start"
( cd $W/conv && python tools/make_alpha_data.py --source auto "$W/hf/dejerine-v2/train/*.parquet" \
    --workers $(nproc) --out $W/hf/$DATA ) || exit 1
echo "[onstart] $(date -u) convert done"
ls -l $W/hf/$DATA
hf upload "$REPO" $W/hf/$DATA "$DATA" --repo-type dataset --commit-message "Converted Dejerine v2 (10 shards)" -q || echo "[onstart] data upload failed"
fi
sync_up() {
  while [ -n "$(find $W/out -name '*.pt' -newermt '90 seconds ago' | head -1)" ]; do sleep 30; done
  cp $W/out/*.json $W/out/*.pt $W/out/train.log $W/stage/ 2>/dev/null
  cp $W/onstart.log $W/stage/
  hf upload "$REPO" $W/stage "runs/$RUN" --repo-type dataset --commit-message "$RUN sync" -q || echo "[onstart] upload failed"
}
# train_alpha.py gives each data-loader worker its own train files and falls back to
# all files when there are fewer files than workers, so a few big files make most
# workers read the same documents. Split the train files into SHARDS files.
SHARDS=${SHARDS:-64}
TRAIN_DIR=$W/hf/$DATA
if [ "$(ls $W/hf/$DATA/train-*.jsonl.gz | wc -l)" -lt "$SHARDS" ]; then
  TRAIN_DIR=$W/split
  if [ ! -f $TRAIN_DIR/.done ]; then
    echo "[onstart] $(date -u) splitting train files into $SHARDS"
    rm -rf $TRAIN_DIR && mkdir -p $TRAIN_DIR
    python - "$W/hf/$DATA" "$TRAIN_DIR" "$SHARDS" <<'PY' || exit 1
import glob, gzip, os, sys
src, dst, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
outs = [gzip.open(os.path.join(dst, f"train-{i:04d}.jsonl.gz"), "wt", encoding="utf-8", compresslevel=1) for i in range(n)]
k = 0
for p in sorted(glob.glob(os.path.join(src, "train-*.jsonl.gz"))):
    with gzip.open(p, "rt", encoding="utf-8") as f:
        for line in f:
            outs[k % n].write(line)
            k += 1
for o in outs:
    o.close()
print("documents", k)
PY
    ln -sf $W/hf/$DATA/dev-0000.jsonl.gz $TRAIN_DIR/dev-0000.jsonl.gz
    touch $TRAIN_DIR/.done
  fi
  ls $TRAIN_DIR | head -3; ls $TRAIN_DIR | wc -l
fi
( while sleep $((SYNC_MIN*60)); do sync_up; done ) &
SYNC_PID=$!
cd code
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)  # the data-loader workers share tensors through file descriptors
echo "[onstart] open files limit $(ulimit -n)"
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True PYTHONIOENCODING=utf-8 python tools/train_alpha.py \
  --data $TRAIN_DIR --out $W/out --examples 10000000 --max-ctx 64 --batch 256 --lr 1e-3 --warmup 1000 --accum 2 \
  --workers $(( $(nproc) - 2 )) --src-keep kokkai=1 --ema 0.999 --compile $RESUME \
  2>&1 | tee -a $W/out/train.log
rc=${PIPESTATUS[0]}
echo "[onstart] $(date -u) train exit $rc"
kill $SYNC_PID 2>/dev/null
sync_up
echo "exit $rc $(date -u)" > $W/stage/DONE
hf upload "$REPO" $W/stage/DONE "runs/$RUN/DONE" --repo-type dataset -q
echo "[onstart] DONE"

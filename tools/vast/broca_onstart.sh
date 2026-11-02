#!/bin/bash
# vast.ai onstart script for Broca continued training (no ssh needed).
# Needs HF_TOKEN (write access to the private dataset repo only) in the vast
# account environment variables. Pulls code (code/train_alpha.py, a copy of
# tools/train_alpha.py at 682ff3c), data and weights from the repo,
# trains, and pushes checkpoints + logs to runs/$RUN_NAME every SYNC_MIN
# minutes. Writes runs/$RUN_NAME/DONE when training ends. The instance does
# not destroy itself; the operator does that through the vast API.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUN=${RUN_NAME:-broca-wiki-2}
SYNC_MIN=${SYNC_MIN:-60}
ALPHA_FROM=${ALPHA_FROM:-14}   # first data/alpha train shard to use (0-13 were used before)
WIKI_COPIES=${WIKI_COPIES:-3}  # list the Wikipedia shards this many times to keep ~20% of examples
EXAMPLES=${EXAMPLES:-200000000}
KEEP_FROM=${KEEP_FROM:-760000}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start"
apt-get update -qq && apt-get install -y -qq gcc >/dev/null
pip install -q -U "huggingface_hub[hf_xet]"
inc=(--include "code/*" "broca-wiki/*" "data/alpha-wiki/*")
for i in $(seq $ALPHA_FROM 52); do inc+=("data/alpha/train-$(printf %04d $i).jsonl.gz"); done
hf download "$REPO" --repo-type dataset --local-dir $W/hf "${inc[@]}" || exit 1
mkdir -p $W/mix $W/out $W/stage
for i in $(seq $ALPHA_FROM 52); do f=train-$(printf %04d $i).jsonl.gz; ln -sf $W/hf/data/alpha/$f $W/mix/$f; done
for c in $(seq 1 $WIKI_COPIES); do
  for f in $W/hf/data/alpha-wiki/train-*.jsonl.gz; do b=$(basename $f .jsonl.gz); ln -sf $f $W/mix/train-w${b#train-}-c$c.jsonl.gz; done
done
ln -sf $W/hf/data/alpha-wiki/dev-0000.jsonl.gz $W/mix/dev-0000.jsonl.gz
cp $W/hf/broca-wiki/* $W/out/
mkdir -p $W/code/tools && cp $W/hf/code/train_alpha.py $W/code/tools/
ls -l $W/mix | head -80
sync_up() {  # $1 = extra include pattern
  # wait until no checkpoint was written in the last 90 s so we never copy a half-written file
  while [ -n "$(find $W/out -name '*.pt' -newermt '90 seconds ago' | head -1)" ]; do sleep 30; done
  cp $W/out/*.json $W/out/train.log $W/out/last.pt $W/out/ema.pt $W/out/train_state.pt $W/stage/ 2>/dev/null
  [ -f $W/out/model.pt ] && cp $W/out/model.pt $W/stage/
  [ -n "${1:-}" ] && cp $W/out/$1 $W/stage/ 2>/dev/null
  cp $W/onstart.log $W/stage/
  hf upload "$REPO" $W/stage "runs/$RUN" --repo-type dataset --commit-message "$RUN sync" -q || echo "[onstart] upload failed"
}
( while sleep $((SYNC_MIN*60)); do sync_up; done ) &
SYNC_PID=$!
cd code
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True PYTHONIOENCODING=utf-8 python tools/train_alpha.py \
  --data $W/mix --out $W/out --examples $EXAMPLES --max-ctx 64 --workers $(( $(nproc) - 2 )) --accum 2 \
  --compile --resume --ema 0.999 --dev-size 2000 --eval-every 39000 --save-every 4000 --keep-from $KEEP_FROM \
  2>&1 | tee -a $W/out/train.log
rc=${PIPESTATUS[0]}
echo "[onstart] $(date -u) train exit $rc"
kill $SYNC_PID 2>/dev/null
sync_up "*-*.pt"
echo "exit $rc $(date -u)" > $W/stage/DONE
hf upload "$REPO" $W/stage/DONE "runs/$RUN/DONE" --repo-type dataset -q
echo "[onstart] DONE"

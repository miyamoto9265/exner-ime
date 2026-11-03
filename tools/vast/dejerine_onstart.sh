#!/bin/bash
# vast.ai onstart script: train Broca from scratch on Dejerine with the same
# settings as Broca (10M examples) (models/alpha-mini), to compare the data.
# EMA is on but does not change training; last.pt holds the plain weights.
# Needs HF_TOKEN (write access to the private dataset repo only) in the vast
# account environment variables. Writes runs/$RUN_NAME/DONE at the end.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUN=${RUN_NAME:-dejerine-10m}
DATA=${DATA_DIR:-dejerine-v2-alpha}
SYNC_MIN=${SYNC_MIN:-30}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start"
apt-get update -qq && apt-get install -y -qq gcc >/dev/null
pip install -q -U "huggingface_hub[hf_xet]"
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/*" --include "$DATA/*" || exit 1
mkdir -p $W/out $W/stage $W/code/tools && cp $W/hf/code/train_alpha.py $W/code/tools/
ls -l $W/hf/$DATA
sync_up() {
  while [ -n "$(find $W/out -name '*.pt' -newermt '90 seconds ago' | head -1)" ]; do sleep 30; done
  cp $W/out/*.json $W/out/*.pt $W/out/train.log $W/stage/ 2>/dev/null
  cp $W/onstart.log $W/stage/
  hf upload "$REPO" $W/stage "runs/$RUN" --repo-type dataset --commit-message "$RUN sync" -q || echo "[onstart] upload failed"
}
( while sleep $((SYNC_MIN*60)); do sync_up; done ) &
SYNC_PID=$!
cd code
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True PYTHONIOENCODING=utf-8 python tools/train_alpha.py \
  --data $W/hf/$DATA --out $W/out --examples 10000000 --max-ctx 64 --batch 256 --lr 1e-3 --warmup 1000 --accum 2 \
  --workers $(( $(nproc) - 2 )) --src-keep kokkai=1 --ema 0.999 --compile \
  2>&1 | tee -a $W/out/train.log
rc=${PIPESTATUS[0]}
echo "[onstart] $(date -u) train exit $rc"
kill $SYNC_PID 2>/dev/null
sync_up
echo "exit $rc $(date -u)" > $W/stage/DONE
hf upload "$REPO" $W/stage/DONE "runs/$RUN/DONE" --repo-type dataset -q
echo "[onstart] DONE"

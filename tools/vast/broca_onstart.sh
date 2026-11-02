#!/bin/bash
# vast.ai onstart script for Broca continued training (no ssh needed).
# Needs HF_TOKEN in the vast account environment variables.
# Pulls code/data/weights from the private HF dataset repo, trains, and
# pushes checkpoints + logs back to HF every SYNC_MIN minutes.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
BRANCH=${GIT_BRANCH:-rename/exner-ime}
COMMIT=${GIT_COMMIT:-682ff3c}
RUN=${RUN_NAME:-broca-wiki-2}
SYNC_MIN=${SYNC_MIN:-60}
W=/workspace; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start"
apt-get update -qq && apt-get install -y -qq git gcc >/dev/null
pip install -q -U "huggingface_hub[hf_xet]"
git clone -q -b "$BRANCH" https://github.com/miyamoto9265/exner-ime.git code && git -C code checkout -q "$COMMIT"
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "data/*" "broca-wiki/*"
mkdir -p $W/out && cp $W/hf/broca-wiki/* $W/out/
sync_up() { hf upload "$REPO" $W/out "runs/$RUN" --repo-type dataset --include "*.pt" "*.json" "*.log" -q || echo "[onstart] upload failed"; }
( while sleep $((SYNC_MIN*60)); do cp $W/onstart.log $W/out/onstart.log; sync_up; done ) &
cd code
python tools/train_alpha.py ${TRAIN_ARGS:?set TRAIN_ARGS} 2>&1 | tee -a $W/out/train.log
echo "[onstart] $(date -u) train exit ${PIPESTATUS[0]}"
cp $W/onstart.log $W/out/onstart.log; sync_up
echo "[onstart] DONE"

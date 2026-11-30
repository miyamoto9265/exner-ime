#!/bin/bash
# vast.ai onstart script: Werni v1-dj3-2000k = v1-dj3-1400k extended to 1,600k steps (2,000k in all) on the
# Dejerine v3 data with 14 more shards (train-0018..0031). Same settings; the LR schedule is joined at the current
# value (--steps-was) and the data position restarts with a new seed (--fresh-data).
# If batch 64 runs out of GPU memory in the first minutes, restarts with batch 32 and twice the steps.
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
# Resumes from the local out dir, else from HF runs/$RUN/train_state.pt (a restart on another machine).
# Uploads the out dir to runs/$RUN/ every SYNC_MIN minutes and at the end, then runs/$RUN/DONE.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUN=${RUN:-v1-dj3-2000k}
PREV=${PREV:-v1-dj3-1400k}  # the run this one continues; its local out dir is renamed on the first start
STEPS=${STEPS:-1600000}
STEPS_WAS=${STEPS_WAS:-1000000}  # the --steps the checkpoint was trained with; the LR schedule is joined without a jump
BATCH=${BATCH:-64}  # the 48-token context is short enough for 64 (192 tokens needed 32)
LR=${LR:-5e-5}
CTX_TOKENS=${CTX_TOKENS:-48}
CTX_CHARS=${CTX_CHARS:-64}
MAX_READING=${MAX_READING:-20}  # longer readings are split at word boundaries (decided 2026-11-06)
SPLIT_LONG=${SPLIT_LONG:-1}
RESET=${RESET:-0}  # 1 = discard a local/HF checkpoint of this run and start over
SEED=${SEED:-2}  # new seed: the data position is not carried over (--fresh-data) because shards were added
INIT=${INIT:-runs/v2-dj3-25k/last.pt}  # start from the 400k weights (same parameters); empty = from the base model
DATA=${DATA:-dejerine-v3-alpha}
SYNC_MIN=${SYNC_MIN:-120}  # every sync leaves ~5GB of old versions in the HF repo; they are pruned from the cloud thread
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start $RUN; $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio  # built for the image torch; transformers fails to import them with the newer torch
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/werni/werni-v3b-code.tar.gz" \
  --include "$DATA/train-*.jsonl.gz" --include "$DATA/dev-*.jsonl.gz" || exit 1
ls -l $W/hf/$DATA
INIT_ARG=""
if [ -n "$INIT" ]; then
  hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$INIT" || exit 1
  INIT_ARG="--init $W/hf/$INIT"; echo "[onstart] init from $INIT"
fi
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/code/werni/werni-v3b-code.tar.gz -C $W/code || exit 1
touch $W/code/nul
mkdir -p $W/data && ln -sf $W/hf/$DATA/train-*.jsonl.gz $W/hf/$DATA/dev-*.jsonl.gz $W/data/
O=$W/out/$RUN; [ "$RESET" = 1 ] && rm -rf $O
[ -n "$PREV" ] && [ -d $W/out/$PREV ] && [ ! -d $O ] && { echo "[onstart] continuing $PREV as $RUN"; mv $W/out/$PREV $O; }
mkdir -p $O
if [ ! -f $O/train_state.pt ] && [ "$RESET" != 1 ]; then
  hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "runs/$RUN/*" -q 2>/dev/null
  if [ -f $W/hf/runs/$RUN/train_state.pt ] && [ ! -f $W/hf/runs/$RUN/DONE ]; then
    echo "[onstart] taking the last checkpoint from HF runs/$RUN"; cp $W/hf/runs/$RUN/* $O/; rm -rf $W/hf/runs/$RUN
  fi
fi
[ -f $O/train.log ] && cat $O/train.log >> $O/train-before-restart.log
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
sync_up() {
  cp $W/onstart.log $O/
  hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --commit-message "$RUN sync" -q \
    || echo "[onstart] upload failed $(date -u)"
}
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
echo "[onstart] $(date -u) training with $NW workers"
train() {
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/data --out $O \
      --steps $STEPS --batch $BATCH --seed $SEED --lr $LR $INIT_ARG --head-lr 1e-3 --draft-bias 10 --noisy-draft 0.3 --workers $NW \
      --ema 0.9998 --eval-every 5000 --save-every 5000 --keep-at 250000,500000,750000,1000000,1250000,1500000 --resume \
      --ctx-tokens $CTX_TOKENS --ctx-chars $CTX_CHARS --score-reg 1e-4 --max-reading $MAX_READING $([ "$SPLIT_LONG" = 1 ] && echo --split-long) $([ "$STEPS_WAS" != "$STEPS" ] && echo --steps-was $STEPS_WAS --fresh-data) \
      >> $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT )
  if ! grep -q "^exit 0 " $O/EXIT && grep -qi "out of memory" $O/train.log && [ "$BATCH" -ge 32 ] && [ ! -f $O/train_state.pt ]; then
    echo "[onstart] batch $BATCH ran out of memory; restarting with batch $((BATCH/2)) and $((STEPS*2)) steps"
    BATCH=$((BATCH/2)); STEPS=$((STEPS*2)); rm -f $O/EXIT; mv $O/train.log $O/train-oom.log
    train
  fi
}
train &
TRAIN_PID=$!
( while sleep $((SYNC_MIN*60)); do [ -f $O/EXIT ] || sync_up; done ) &
SYNC_PID=$!
( while sleep 300; do echo "[$RUN] $(grep -E '^[0-9]+/|dev|再開' $O/train.log | tail -1)"; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
MON_PID=$!
wait $TRAIN_PID
kill $SYNC_PID $MON_PID 2>/dev/null
sync_up
if grep -q "^exit 0 " $O/EXIT; then
  cp $O/EXIT $O/DONE; hf upload "$REPO" $O/DONE "runs/$RUN/DONE" --repo-type dataset -q
else  # a crash leaves no DONE, so a restart resumes
  hf upload "$REPO" $O/EXIT "runs/$RUN/FAILED" --repo-type dataset -q
fi
echo "[onstart] $(date -u) $RUN $(cat $O/EXIT) ALL DONE"

#!/bin/bash
# vast.ai onstart script: Werni main run on Cajal v1 (HF cajal-v1/, 50 shards not seen by v1-dj3-2000k + dev).
# Starts from runs/v1-dj3-2000k/last.pt and trains STEPS more steps with the same settings as v1-dj3-2000k
# (batch 64, 48-token context, readings split at 20 chars), plus --juu-var (some じゅっ readings become じっ).
# RUN is named by the cumulative steps: v1-cj1-<2000k + STEPS>.
# Resumes from the local out dir, else from HF runs/$RUN/train_state.pt (a restart on another machine).
# Uploads the out dir to runs/$RUN/ every SYNC_MIN minutes, then removes old versions from the HF repo
# (the private storage limit counts them; tools/vast/hf_prune.py). At the end runs/$RUN/DONE (or FAILED).
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
STEPS=${STEPS:-3000000}
RUN=${RUN:-v1-cj1-$(( (2000000 + STEPS) / 1000 ))k}
BATCH=${BATCH:-64}
LR=${LR:-5e-5}
HEAD_LR=${HEAD_LR:-1e-3}
JUU_VAR=${JUU_VAR:-0.3}
SEED=${SEED:-3}
INIT=${INIT:-runs/v1-dj3-2000k/last.pt}
DATA=${DATA:-cajal-v1}
CODE=${CODE:-code/werni/werni-cajal-main-code.tar.gz}
KEEP_AT=${KEEP_AT:-1000000,2000000}
SYNC_MIN=${SYNC_MIN:-120}
RESET=${RESET:-0}  # 1 = discard a local/HF checkpoint of this run and start over
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start $RUN ($STEPS steps); $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio  # built for the image torch; transformers fails to import them with the newer torch
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "code/werni/hf_prune.py" \
  --include "$DATA/train-*.jsonl.gz" --include "$DATA/dev-*.jsonl.gz" --include "$INIT" || exit 1
echo "[onstart] $(ls $W/hf/$DATA | wc -l) data files, $(du -sh $W/hf/$DATA | cut -f1)"
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
touch $W/code/nul
O=$W/out/$RUN; [ "$RESET" = 1 ] && rm -rf $O
mkdir -p $O
if [ ! -f $O/train_state.pt ] && [ "$RESET" != 1 ]; then
  hf download "$REPO" --repo-type dataset --local-dir $W/hfrun --include "runs/$RUN/*" -q 2>/dev/null
  if [ -f $W/hfrun/runs/$RUN/train_state.pt ] && [ ! -f $W/hfrun/runs/$RUN/DONE ]; then
    echo "[onstart] taking the last checkpoint from HF runs/$RUN"; cp $W/hfrun/runs/$RUN/* $O/
  fi
  rm -rf $W/hfrun
fi
[ -f $O/train.log ] && cat $O/train.log >> $O/train-before-restart.log && : > $O/train.log
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
sync_up() {
  cp $W/onstart.log $O/
  if hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --commit-message "$RUN sync" -q; then
    python $W/hf/code/werni/hf_prune.py "$REPO" --yes || echo "[onstart] prune failed $(date -u)"
  else
    echo "[onstart] upload failed $(date -u)"
  fi
}
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
echo "[onstart] $(date -u) training with $NW workers"
( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/hf/$DATA --out $O \
    --steps $STEPS --batch $BATCH --seed $SEED --lr $LR --init $W/hf/$INIT --head-lr $HEAD_LR --draft-bias 10 --noisy-draft 0.3 \
    --workers $NW --ema 0.9998 --eval-every 5000 --save-every 5000 --keep-at $KEEP_AT --resume \
    --ctx-tokens 48 --ctx-chars 64 --score-reg 1e-4 --max-reading 20 --split-long --juu-var $JUU_VAR \
    >> $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT ) &
TRAIN_PID=$!
( while sleep $((SYNC_MIN*60)); do [ -f $O/EXIT ] || sync_up; done ) &
SYNC_PID=$!
( while sleep 300; do echo "[$RUN] $(grep -E '^[0-9]+/|dev|再開' $O/train.log | tail -1)"; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
MON_PID=$!
wait $TRAIN_PID
kill $SYNC_PID $MON_PID 2>/dev/null
if grep -q "^exit 0 " $O/EXIT; then
  rm -f $O/train_state.pt  # finished: the resume file is not needed (and is the largest file)
  sync_up
  cp $O/EXIT $O/DONE; hf upload "$REPO" $O/DONE "runs/$RUN/DONE" --repo-type dataset -q
else  # a crash leaves no DONE, so a restart resumes
  sync_up
  hf upload "$REPO" $O/EXIT "runs/$RUN/FAILED" --repo-type dataset -q
fi
echo "[onstart] $(date -u) $RUN $(cat $O/EXIT) ALL DONE"

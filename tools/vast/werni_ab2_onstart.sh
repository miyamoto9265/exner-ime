#!/bin/bash
# vast.ai onstart script: second A/B on the Mozc cost term, started from the v1-dj-300k weights.
#   v1-dj-ab-c-30k : the usual loss + the CRF loss without the cost term, with the cost coefficient frozen
#                    (--nocost-loss 1 --freeze-cost). Compare with v1-dj-ab-a-30k (usual loss) and -b (coefficient free).
# One process, 30k steps, batch 16, context 48 tokens / 64 chars (the v1 settings).
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUNS=${RUNS:-"v1-dj-ab-c-30k"}
INIT=${INIT:-runs/v1-dj-300k/last.pt}
SYNC_MIN=${SYNC_MIN:-30}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start A/B; $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM"
nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || {
  pip uninstall -y -q torchvision torchaudio
  pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
}
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/werni/werni-v2-code.tar.gz" --include "$INIT" \
  --include "dejerine-v2-alpha/train-0000.jsonl.gz" --include "dejerine-v2-alpha/train-0001.jsonl.gz" \
  --include "dejerine-v2-alpha/dev-0000.jsonl.gz" || exit 1
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/code/werni/werni-v2-code.tar.gz -C $W/code || exit 1
touch $W/code/nul
mkdir -p $W/data && ln -sf $W/hf/dejerine-v2-alpha/train-0000.jsonl.gz $W/hf/dejerine-v2-alpha/train-0001.jsonl.gz \
  $W/hf/dejerine-v2-alpha/dev-0000.jsonl.gz $W/data/
sync_up() {  # $1 = run
  local O=$W/out/$1
  cp $W/onstart.log $O/
  hf upload "$REPO" $O "runs/$1" --repo-type dataset --exclude "*.tmp" --commit-message "$1 sync" -q || echo "[onstart] $1 upload failed"
}
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
PIDS=""
for RUN in $RUNS; do
  O=$W/out/$RUN; rm -rf $O; mkdir -p $O  # no resume: a restart trains from scratch
  EXTRA=""; [ "$RUN" = v1-dj-ab-b-30k ] && EXTRA="--nocost-loss 1.0"; [ "$RUN" = v1-dj-ab-c-30k ] && EXTRA="--nocost-loss 1.0 --freeze-cost"
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/data --out $O \
      --steps 30000 --batch 16 --seed 1 --lr 5e-5 --head-lr 1e-3 --draft-bias 10 --noisy-draft 0.3 --workers $NW \
      --init $W/hf/$INIT --eval-every 5000 --keep-at 15000 $EXTRA \
      > $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT ) &
  PIDS="$PIDS $!"
  echo "[onstart] $(date -u) started $RUN ($EXTRA)"
done
( while sleep $((SYNC_MIN*60)); do for RUN in $RUNS; do [ -f $W/out/$RUN/EXIT ] || sync_up $RUN; done; done ) &
SYNC_PID=$!
( while sleep 300; do for RUN in $RUNS; do echo "[$RUN] $(grep -E '^[0-9]+/|dev' $W/out/$RUN/train.log | tail -1)"; done; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
MON_PID=$!
for p in $PIDS; do wait $p; done
kill $SYNC_PID $MON_PID 2>/dev/null
for RUN in $RUNS; do
  sync_up $RUN
  if grep -q "^exit 0 " $W/out/$RUN/EXIT; then cp $W/out/$RUN/EXIT $W/out/$RUN/DONE; hf upload "$REPO" $W/out/$RUN/DONE "runs/$RUN/DONE" --repo-type dataset -q
  else hf upload "$REPO" $W/out/$RUN/EXIT "runs/$RUN/FAILED" --repo-type dataset -q; fi
  echo "[onstart] $RUN $(cat $W/out/$RUN/EXIT)"
done
echo "[onstart] $(date -u) ALL DONE"

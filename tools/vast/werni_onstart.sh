#!/bin/bash
# vast.ai onstart script: Werni small-scale data comparison (alpha vs Dejerine).
# Trains two runs at once on one GPU with the werni-v1-b arguments, only --data differs:
#   werni-v1-dj      : Dejerine v2 (dejerine-v2-alpha train-0000/0001; train-0002 has 803 docs and is left out)
#   werni-v1-b-vast  : data/alpha (rerun of werni-v1-b on this GPU, to see run-to-run noise)
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
# Uploads out dirs to runs/<RUN>/ every SYNC_MIN minutes and at the end, then runs/<RUN>/DONE.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUNS=${RUNS:-"werni-v1-dj werni-v1-b-vast"}
SYNC_MIN=${SYNC_MIN:-30}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start; $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio  # built for the image torch; transformers fails to import them with the newer torch
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)"
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/werni/*" || exit 1
mkdir -p $W/code && tar -xzf $W/hf/code/werni/werni-code.tar.gz -C $W/code || exit 1
for RUN in $RUNS; do
  case $RUN in
    werni-v1-dj)
      hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "dejerine-v2-alpha/train-0000.jsonl.gz" \
        --include "dejerine-v2-alpha/train-0001.jsonl.gz" --include "dejerine-v2-alpha/dev-0000.jsonl.gz" || exit 1
      mkdir -p $W/data/$RUN
      ln -sf $W/hf/dejerine-v2-alpha/train-0000.jsonl.gz $W/hf/dejerine-v2-alpha/train-0001.jsonl.gz \
        $W/hf/dejerine-v2-alpha/dev-0000.jsonl.gz $W/data/$RUN/ ;;
    werni-v1-b-vast)
      hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "data/alpha/train-*" --include "data/alpha/dev-0000.jsonl.gz" || exit 1
      ln -sfn $W/hf/data/alpha $W/data/$RUN ;;
  esac
  echo "[onstart] $RUN data:"; ls -lL $W/data/$RUN | head -5; ls $W/data/$RUN | wc -l
done
python -c "import huggingface_hub" || exit 1
sync_up() {  # $1 = run
  local RUN=$1 O=$W/out/$1 S=$W/stage/$1
  mkdir -p $S
  while [ -n "$(find $O -name '*.pt' -newermt '90 seconds ago' | head -1)" ]; do sleep 30; done
  cp $O/*.pt $O/*.json $O/base.txt $O/train.log $S/ 2>/dev/null
  cp $W/onstart.log $S/
  hf upload "$REPO" $S "runs/$RUN" --repo-type dataset --commit-message "$RUN sync" -q || echo "[onstart] $RUN upload failed"
}
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
touch $W/code/nul
PIDS=""
for RUN in $RUNS; do
  rm -rf $W/out/$RUN $W/stage/$RUN; mkdir -p $W/out/$RUN  # no resume: a restart trains from scratch
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/data/$RUN --out $W/out/$RUN \
      --steps 30000 --batch 16 --seed 0 --lr 5e-5 --head-lr 1e-3 --draft-bias 10 --noisy-draft 0.3 --workers 6 \
      > $W/out/$RUN/train.log 2>&1; echo "exit $? $(date -u)" > $W/out/$RUN/EXIT ) &
  PIDS="$PIDS $!"
  echo "[onstart] $(date -u) started $RUN"
done
( while sleep $((SYNC_MIN*60)); do for RUN in $RUNS; do [ -f $W/out/$RUN/EXIT ] || sync_up $RUN; done; done ) &
SYNC_PID=$!
( while sleep 300; do for RUN in $RUNS; do echo "[$RUN] $(grep -E '^[0-9]+/|dev' $W/out/$RUN/train.log | tail -1)"; done; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
MON_PID=$!
for p in $PIDS; do wait $p; done
kill $SYNC_PID $MON_PID 2>/dev/null
for RUN in $RUNS; do
  sync_up $RUN
  cp $W/out/$RUN/EXIT $W/stage/$RUN/DONE
  hf upload "$REPO" $W/stage/$RUN/DONE "runs/$RUN/DONE" --repo-type dataset -q
  echo "[onstart] $RUN $(cat $W/out/$RUN/EXIT)"
done
echo "[onstart] $(date -u) ALL DONE"

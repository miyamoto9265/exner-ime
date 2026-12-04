#!/bin/bash
# vast.ai onstart script: Cajal reading control. Starting from Werni v1-dj3-2000k, trains STEPS steps once per
# reading mode (ARMS) on the same sentences with the same Cajal cutting; only the readings differ:
#   mecab = v3 (MeCab) readings / ojt = OpenJTalk readings / excl = OpenJTalk, words where the two disagree are left out.
# Each arm uploads last.pt, ema.pt, configs and logs to runs/cj-ctl-<arm>/ when it ends; then runs/cj-ctl/DONE.
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
ARMS=${ARMS:-"ojt excl mecab"}
STEPS=${STEPS:-30000}
BATCH=${BATCH:-64}
LR=${LR:-2e-5}
SEED=${SEED:-7}
INIT=${INIT:-runs/v1-dj3-2000k/last.pt}
DATA=${DATA:-cajal-ctl}
CODE=${CODE:-code/werni/werni-cajal-code.tar.gz}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start cajal control; arms: $ARMS; $(nproc) cores"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "$DATA/*" --include "$INIT" || exit 1
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
touch $W/code/nul
ls -l $W/hf/$DATA
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
for ARM in $ARMS; do
  RUN=cj-ctl-$ARM; O=$W/out/$RUN
  if hf download "$REPO" --repo-type dataset --local-dir $W/chk --include "runs/$RUN/DONE" -q 2>/dev/null && [ -f $W/chk/runs/$RUN/DONE ]; then
    echo "[onstart] $RUN already done"; continue
  fi
  rm -rf $O; mkdir -p $O
  echo "[onstart] $(date -u) training $RUN with $NW workers"
  ( while sleep 300; do echo "[$RUN] $(grep -E '^[0-9]+/|dev' $O/train.log | tail -1)"; done ) &
  MON=$!
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/hf/$DATA --out $O --cajal $ARM \
      --steps $STEPS --batch $BATCH --seed $SEED --lr $LR --init $W/hf/$INIT --head-lr ${HEAD_LR:-4e-4} --draft-bias 10 --noisy-draft 0.3 \
      --workers $NW --ema 0.9998 --eval-every 5000 --ctx-tokens 48 --ctx-chars 64 --score-reg 1e-4 --max-reading 20 --split-long \
      > $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT )
  kill $MON 2>/dev/null
  cp $W/onstart.log $O/; rm -f $O/model.pt $O/train_state.pt
  grep -q "^exit 0 " $O/EXIT && cp $O/EXIT $O/DONE
  hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --commit-message "$RUN" -q || echo "[onstart] upload failed"
  tail -3 $O/train.log
done
date -u > $W/DONE; hf upload "$REPO" $W/DONE "runs/cj-ctl/DONE" --repo-type dataset -q
echo "[onstart] $(date -u) ALL DONE"

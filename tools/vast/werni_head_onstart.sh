#!/bin/bash
# vast.ai onstart script: features for the confusable-word correction head (thread "次の学習に入れる工夫を探す").
# Runs tools/cajal/head_feats.py with Werni v1-cj1-5000k EMA on HF head/head-train.pkl and head/head-dev.pkl
# (occurrences of both words of the 2,848 "書き分ける" pairs, mined from Cajal v1 train-0032..0081 and dev-0000)
# and uploads the features to runs/head-r1/, then runs/head-r1/DONE. Fitting the heads is done elsewhere (CPU).
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
INIT=${INIT:-runs/v1-cj1-5000k/ema.pt}
CODE=${CODE:-code/werni/werni-head-code.tar.gz}
RUN=${RUN:-head-r1}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start; $(nproc) cores"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
INITDIR=$(dirname $INIT)
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "head/*" \
  --include "$INIT" --include "$INITDIR/*.json" --include "$INITDIR/*.txt" || exit 1
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
touch $W/code/nul
NW=$(( $(nproc) - 2 )); [ $NW -gt 30 ] && NW=30; [ $NW -lt 4 ] && NW=4
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
O=$W/out/$RUN; mkdir -p $O
for P in dev train; do
  echo "[onstart] $(date -u) features $P with $NW workers"
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/head_feats.py $W/hf/$INIT $W/hf/head/head-$P.pkl $O/$P --device cuda --workers $NW --batch 128 ) || echo "[onstart] $P failed"
done
cp $W/onstart.log $O/
date -u > $O/DONE
hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --commit-message "$RUN" -q || echo "[onstart] upload failed"
echo "[onstart] $(date -u) all done"

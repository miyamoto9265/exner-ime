#!/bin/bash
# vast.ai onstart script: Cajal example-selection control. Starting from Werni v1-dj3-2000k, trains STEPS steps on the
# Cajal-form data (OpenJTalk readings, notation normalised, old cutting). ARM picks the selection:
#   0  = examples drawn as they come (--easy-keep 1)
#   50 = examples without a hard word in the converted span are kept with probability EASY_KEEP, so about half
#        of the examples contain a hard word.
# Uploads last.pt, ema.pt, configs and logs to runs/cj-sel-<ARM>/ when it ends, then DONE.
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
ARM=${ARM:-0}
EASY_KEEP=${EASY_KEEP:-1}
STEPS=${STEPS:-30000}
BATCH=${BATCH:-64}
LR=${LR:-2e-5}
SEED=${SEED:-7}
INIT=${INIT:-runs/v1-dj3-2000k/last.pt}
DATA=${DATA:-cajal-sel}
CODE=${CODE:-code/werni/werni-sel-code.tar.gz}
RUN=cj-sel-$ARM
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start $RUN; easy-keep $EASY_KEEP; $(nproc) cores"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
if [ -f $W/out/$RUN/DONE ]; then echo "[onstart] already done"; exit 0; fi
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "$DATA/*" --include "$INIT" || exit 1
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
touch $W/code/nul
ls $W/hf/$DATA | head -5; ls $W/hf/$DATA | wc -l
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
O=$W/out/$RUN; rm -rf $O; mkdir -p $O
echo "[onstart] $(date -u) training $RUN with $NW workers"
( while sleep 300; do echo "[$RUN] $(grep -E '^[0-9]+/|dev' $O/train.log | tail -1)"; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
MON=$!
( while sleep 2700; do cp $W/onstart.log $O/; hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --exclude "*.pt" --commit-message "$RUN log" -q; done ) &
SYN=$!
( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/hf/$DATA --out $O --easy-keep $EASY_KEEP \
    --steps $STEPS --batch $BATCH --seed $SEED --lr $LR --init $W/hf/$INIT --head-lr ${HEAD_LR:-4e-4} --draft-bias 10 --noisy-draft 0.3 \
    --workers $NW --ema 0.9998 --eval-every 5000 --ctx-tokens 48 --ctx-chars 64 --score-reg 1e-4 --max-reading 20 --split-long \
    > $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT )
kill $MON $SYN 2>/dev/null
cp $W/onstart.log $O/; rm -f $O/model.pt $O/train_state.pt
grep -q "^exit 0 " $O/EXIT && cp $O/EXIT $O/DONE
hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --commit-message "$RUN" -q || echo "[onstart] upload failed"
tail -3 $O/train.log
# word-level confusion scan on held-out documents (tools/cajal/scan_errors.py), 6 processes sharing the GPU
scan() {  # scan <weights> <name>
  mkdir -p $W/scan/$2; pids=""
  for k in 0 1 2 3 4 5; do
    ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/scan_errors.py $1 $W/hf/$DATA/scan/devscan.jsonl.gz $W/scan/$2/part-$k.json --part $k/6 > $W/scan/$2/log-$k 2>&1 ) &
    pids="$pids $!"
  done; wait $pids  # a bare wait would also wait for the tee of the exec above and never return
  tail -1 $W/scan/$2/log-0
  hf upload "$REPO" $W/scan/$2 "runs/$RUN/scan-$2" --repo-type dataset -q || echo "[onstart] scan upload failed"
}
if grep -q "^exit 0 " $O/EXIT; then
  hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$DATA/scan/*" -q
  scan $O/ema.pt ema
  if [ "$ARM" = 0 ]; then
    hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "runs/v1-dj3-2000k/ema.pt" --include "runs/v1-dj3-2000k/*.json" --include "runs/v1-dj3-2000k/*.txt" -q
    scan $W/hf/runs/v1-dj3-2000k/ema.pt base
  fi
fi
echo "[onstart] $(date -u) $RUN $(cat $O/EXIT) ALL DONE"
cp $W/onstart.log $O/; hf upload "$REPO" $O/onstart.log "runs/$RUN/onstart.log" --repo-type dataset --commit-message "$RUN all done" -q

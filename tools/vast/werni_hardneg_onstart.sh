#!/bin/bash
# vast.ai onstart script: hard negatives for confusable homophones (thread "同音異義語の取り違えを学習で減らす").
# Runs the ARMS one after another on one machine, each STEPS steps from INIT (Werni v1-cj1-5000k EMA) on the examples
# of the genmai distillation control (HF distill-v1/, made from Cajal v1 train-0032) with the same settings as its
# no-distillation arm runs/dst1-l0-30k (seed 5, head-lr 2e-4), which is therefore the control. CTL names that run;
# it is only measured here, not trained again.
#   m1  = --hard-margin 1: in the loss only, the score of a same-span word that forms a "書き分ける" pair with the gold
#         word (tools/cajal/hard_pairs_r1.json, pairs confused at 1% or more) gets +1 (softmax-margin)
#   rp  = --hard-repel 0.1: penalise the cosine similarity of the word vectors of such pairs (pushes embeddings apart)
# After each arm: benchmarks last.pt and ema.pt (tools/werni_bench.py: AJIMEE, MCK-p1, CulturaX/FineWeb2-bench-r2) and
# a word-level confusion scan of ema.pt on held-out Cajal dev documents; INIT is measured the same way once.
# Uploads to runs/hn-<arm>-<steps/1000>k/ (runs/hn-base/ for INIT, runs/hn-$CTL/ for the control's measurements),
# then runs/hn-ALLDONE.
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
ARMS=${ARMS:-"m1 rp"}
CTL=${CTL:-dst1-l0-30k}
STEPS=${STEPS:-30000}
BATCH=${BATCH:-64}
LR=${LR:-2e-5}
SEED=${SEED:-5}
INIT=${INIT:-runs/v1-cj1-5000k/ema.pt}
DATA=${DATA:-distill-v1}
HN=${HN:-hardneg}
CODE=${CODE:-code/werni/werni-hardneg-code.tar.gz}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start arms '$ARMS' ($STEPS steps); $(nproc) cores"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
INITDIR=$(dirname $INIT)
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "$DATA/*" --include "$HN/*" --include "cajal-v1/dev-0000.jsonl.gz" \
  --include "runs/$CTL/last.pt" --include "runs/$CTL/ema.pt" --include "runs/$CTL/*.json" --include "runs/$CTL/*.txt" \
  --include "$INIT" --include "$INITDIR/*.json" --include "$INITDIR/*.txt" --include "eval/ext/AJIMEE-Bench/*" --include "eval/mck-p1/*" || exit 1
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
touch $W/code/nul
ln -sf $W/hf/cajal-v1/dev-0000.jsonl.gz $W/hf/$DATA/dev-0000.jsonl.gz
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
B="--ajimee $W/hf/eval/ext/AJIMEE-Bench/JWTD_v2/v1/evaluation_items.json --mck $W/hf/eval/mck-p1/items.jsonl \
   --bench cx=$W/hf/$HN/culturax-bench-r2.jsonl --bench fw=$W/hf/$HN/fineweb2-bench-r2.jsonl --device cuda"
measure() {  # measure <weights> <out dir> <name>: benchmarks + confusion scan (6 processes sharing the GPU)
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/werni_bench.py $1 $2/bench-$3.json $B > $2/bench-$3.log 2>&1 ); tail -1 $2/bench-$3.log
  if [ "$3" != last ]; then
    mkdir -p $2/scan-$3
    for k in 0 1 2 3 4 5; do
      ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/scan_errors.py $1 $W/hf/$HN/devscan-hn.jsonl.gz $2/scan-$3/part-$k.json --part $k/6 > $2/scan-$3/log-$k 2>&1 ) &
      PIDS[$k]=$!
    done
    wait ${PIDS[@]}; tail -1 $2/scan-$3/log-0
  fi
}
up() { hf upload "$REPO" $1 "runs/$2" --repo-type dataset --exclude "*.tmp" --commit-message "$2" -q || echo "[onstart] upload $2 failed"; }
if ! hf download "$REPO" --repo-type dataset --local-dir $W/done --include "runs/hn-base/DONE" -q 2>/dev/null || [ ! -f $W/done/runs/hn-base/DONE ]; then
  O=$W/out/hn-base; mkdir -p $O; cp $W/hf/$INITDIR/*.json $W/hf/$INITDIR/*.txt $O/ 2>/dev/null
  echo "[onstart] $(date -u) measuring INIT"; measure $W/hf/$INIT $O ema; date -u > $O/DONE; up $O hn-base
fi
if ! hf download "$REPO" --repo-type dataset --local-dir $W/done --include "runs/hn-$CTL/DONE" -q 2>/dev/null || [ ! -f $W/done/runs/hn-$CTL/DONE ]; then
  O=$W/out/hn-$CTL; mkdir -p $O
  echo "[onstart] $(date -u) measuring the control $CTL"
  measure $W/hf/runs/$CTL/last.pt $O last; measure $W/hf/runs/$CTL/ema.pt $O ema; date -u > $O/DONE; up $O hn-$CTL
fi
for ARM in $ARMS; do
  RUN=hn-$ARM-$(( STEPS / 1000 ))k
  hf download "$REPO" --repo-type dataset --local-dir $W/done --include "runs/$RUN/DONE" -q 2>/dev/null
  if [ -f $W/done/runs/$RUN/DONE ]; then echo "[onstart] $RUN already done"; continue; fi
  case $ARM in
    m1)  X="--hard-margin 1 --hard-pairs tools/cajal/hard_pairs_r1.json" ;;
    rp)  X="--hard-repel 0.1 --hard-pairs tools/cajal/hard_pairs_r1.json" ;;
    *)   echo "unknown arm $ARM"; continue ;;
  esac
  O=$W/out/$RUN; rm -rf $O; mkdir -p $O
  echo "[onstart] $(date -u) training $RUN with $NW workers: $X"
  ( while sleep 300; do echo "[$RUN] $(grep -E '^[0-9]+/|dev' $O/train.log | tail -1)"; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
  MON=$!
  ( while sleep 2700; do cp $W/onstart.log $O/; hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --exclude "*.pt" --commit-message "$RUN log" -q; done ) &
  SYN=$!
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/hf/$DATA --examples --out $O $X \
      --steps $STEPS --batch $BATCH --seed $SEED --lr $LR --init $W/hf/$INIT --head-lr ${HEAD_LR:-2e-4} --draft-bias 10 --noisy-draft 0.3 \
      --workers $NW --ema 0.9998 --eval-every 5000 --ctx-tokens 48 --ctx-chars 64 --score-reg 1e-4 --max-reading 20 --split-long \
      > $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT )
  kill $MON $SYN 2>/dev/null
  rm -f $O/model.pt $O/train_state.pt
  if grep -q "^exit 0 " $O/EXIT; then
    measure $O/last.pt $O last
    measure $O/ema.pt $O ema
    cp $O/EXIT $O/DONE
  fi
  cp $W/onstart.log $O/; up $O $RUN
  tail -3 $O/train.log
done
echo "[onstart] $(date -u) ALL DONE"
mkdir -p $W/fin; cp $W/onstart.log $W/fin/; date -u > $W/fin/ALLDONE; up $W/fin hn-ALLDONE

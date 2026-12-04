#!/bin/bash
# vast.ai onstart script: genmai-310M からの蒸留の対照（Werni v1-cj1-5000k の EMA から 3 本）。
# 1) Cajal v1 の train-0032 から本番と同じ切り方で例を作り、取り違えやすい語を含む例に Werni の上位 8 本 + 正解と
#    genmai-310M の log p を付ける（tools/distill/make_distill.py、PARTS プロセス並行）。HF distill-v1/ に上げる。
# 2) 同じ例で STEPS 歩ずつ 3 本: 蒸留なし（--distill 0）、0.3、1.0。結果は HF runs/<RUN>/、全部終われば runs/$TAG-DONE。
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
STEPS=${STEPS:-30000}
NEX=${NEX:-2000000}       # 作る例の数（STEPS × 64 より少し多く）
PARTS=${PARTS:-4}
LAMBDAS=${LAMBDAS:-0,0.3,1.0}
TEMP=${TEMP:-1.0}
TAG=${TAG:-dst1}
INIT=${INIT:-runs/v1-cj1-5000k/ema.pt}
CODE=${CODE:-code/werni/werni-distill-code.tar.gz}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start $TAG; $(nproc) cores"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
R=$(dirname $INIT)
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "code/werni/hard_words.tsv" \
  --include "cajal-v1/train-0032.jsonl.gz" --include "cajal-v1/dev-0000.jsonl.gz" --include "$INIT" \
  --include "$R/base.txt" --include "$R/tokenizer*.json" --include "$R/werni_config.json" || exit 1
hf download subdiox/genmai-310M --revision v1.0.1 --local-dir $W/genmai --include "*.json" --include "model.safetensors" || exit 1
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
D=$W/dd; mkdir -p $D
if [ ! -f $D/MADE ]; then
  echo "[onstart] $(date -u) making $NEX examples in $PARTS parts"
  pids=()
  for i in $(seq 0 $((PARTS-1))); do
    ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/distill/make_distill.py --data $W/hf/cajal-v1 --shards train-0032 \
        --werni $W/hf/$INIT --teacher $W/genmai --hard $W/hf/code/werni/hard_words.tsv --part $i/$PARTS \
        --limit $((NEX / PARTS)) --seed $((10 + i)) --out $D/train-000$i.jsonl.gz > $W/make-$i.log 2>&1 ) &
    pids+=($!)
  done
  ok=1; for p in "${pids[@]}"; do wait $p || ok=0; done
  tail -n 2 $W/make-*.log
  [ $ok = 1 ] || { echo "[onstart] make failed"; hf upload "$REPO" $W/onstart.log "runs/$TAG-FAILED" --repo-type dataset -q; exit 1; }
  touch $D/MADE
  hf upload "$REPO" $D "distill-v1" --repo-type dataset --include "train-*.jsonl.gz" --commit-message "$TAG distill data" -q
fi
ln -sf $W/hf/cajal-v1/dev-0000.jsonl.gz $D/dev-0000.jsonl.gz
NW=$(( $(nproc) - 4 )); [ $NW -gt 28 ] && NW=28; [ $NW -lt 4 ] && NW=4
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
for L in ${LAMBDAS//,/ }; do
  RUN=$TAG-l${L//./}-$((STEPS / 1000))k
  O=$W/out/$RUN; mkdir -p $O
  [ -f $O/EXIT ] && grep -q "^exit 0 " $O/EXIT && continue
  echo "[onstart] $(date -u) training $RUN (distill $L)"
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $D --examples --distill $L --distill-temp $TEMP \
      --out $O --steps $STEPS --batch 64 --seed 5 --lr 2e-5 --head-lr 2e-4 --init $W/hf/$INIT --draft-bias 10 --noisy-draft 0.3 \
      --workers $NW --ema 0.9998 --eval-every 5000 --ctx-tokens 48 --ctx-chars 64 --score-reg 1e-4 --max-reading 20 --split-long \
      > $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT )
  cp $W/onstart.log $O/
  hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --commit-message "$RUN" -q || echo "[onstart] upload failed $RUN"
done
echo "done $(date -u)" > $W/DONE; hf upload "$REPO" $W/DONE "runs/$TAG-DONE" --repo-type dataset -q
echo "[onstart] $(date -u) $TAG ALL DONE"

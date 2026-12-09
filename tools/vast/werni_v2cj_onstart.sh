#!/bin/bash
# vast.ai onstart script: Werni v2-cj1-10m main run (5,000k more steps from runs/v1-cj1-5000k/last.pt, 10,000k in total).
# Data: HF cajal-v2/ (tools/vast/v2_data_prep_onstart.sh): the 90 rebuilt Cajal v1 shards train-0082..0171 with the
# homophone misuse fixes, 30 pair-sentence files train-b000..b029 (dictionary v1.4, same amount per reading group)
# and dev-0000. With 30 workers each worker reads 3 Cajal shards + 1 pair file (needs 34+ cores).
# Same model settings as v1-cj1-5000k (batch 64, 48-token context, readings split at 20 chars, --juu-var), plus
# --read-var (words with two readings get the other reading at the rates in tools/cajal/read_var.json) and
# --soft-pairs (either spelling of the preference pairs counts as right). Learning rate WSD: warmup over WARMUP steps,
# constant, then down to 0 from DECAY_START as peak x (1 - sqrt(fraction of the decay done)) (Hägele et al. 2024). At 500k the weights and the resume state are kept (decision point).
# Resumes from the local out dir, else from HF runs/$RUN/train_state.pt (a restart on another machine).
# Uploads the out dir to runs/$RUN/ every SYNC_MIN minutes, then removes old versions from the HF repo
# (the private storage limit counts them; tools/vast/hf_prune.py). At the end runs/$RUN/DONE (or FAILED).
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
STEPS=${STEPS:-5000000}
RUN=${RUN:-run-33}  # 旧名 v2-cj1-10m(2026-12-04 の命名で run-33)
BATCH=${BATCH:-64}
LR=${LR:-3e-5}
HEAD_LR=${HEAD_LR:-6e-4}
WARMUP=${WARMUP:-5000}
JUU_VAR=${JUU_VAR:-0.3}
SEED=${SEED:-4}
INIT=${INIT:-runs/v1-cj1-5000k/last.pt}
DATA=${DATA:-cajal-v2}
CODE=${CODE:-code/werni/werni-v2cj-code.tar.gz}
WORKERS=${WORKERS:-30}
READ_VAR=${READ_VAR:-tools/cajal/read_var.json}
SOFT_PAIRS=${SOFT_PAIRS:-tools/cajal/soft_pairs_r1.json}
KEEP_AT=${KEEP_AT:-500000,1000000,1500000,2000000,3000000,4000000}
# 判断の関門(500k: 壊れていないか、1,500k・2,000k: 続けるか)。ここの再開用の状態を残し、下げた枝を回す
KEEP_STATE_AT=${KEEP_STATE_AT:-500000,1500000,2000000}
DECAY_START=${DECAY_START:-4500000}     # WSD: ウォームアップ → 一定 → ここから 1-sqrt で 0
# 枝: BRANCH_FROM=<歩数> で、本線 runs/$RUN/step<歩数>-train_state.pt から学習率を 1-sqrt で 0 まで BRANCH_STEPS 歩
# 下げる枝を runs/$RUN-d<歩数/1000>k/ に作る(本線とは別の機で。本線は影響を受けない)
BRANCH_FROM=${BRANCH_FROM:-}
# 同じ機で本線を止めて枝に移る: HF code/werni/ctl/$RUN.env(例 BRANCH_FROM=500000)があれば読んでから再起動する
if [ -z "$BRANCH_FROM" ]; then
  pip install -q "huggingface_hub[hf_xet]>=1.5,<2.0" >/dev/null 2>&1
  rm -rf /tmp/ctl && hf download "$REPO" "code/werni/ctl/$RUN.env" --repo-type dataset --local-dir /tmp/ctl -q >/dev/null 2>&1 \
    && . "/tmp/ctl/code/werni/ctl/$RUN.env" && echo "[onstart] control file: BRANCH_FROM=${BRANCH_FROM:-}"
fi
BRANCH_STEPS=${BRANCH_STEPS:-50000}
MAIN_RUN=$RUN
if [ -n "$BRANCH_FROM" ]; then
  RUN=$MAIN_RUN-d$((BRANCH_FROM / 1000))k; STEPS=$((BRANCH_FROM + BRANCH_STEPS)); DECAY_START=$BRANCH_FROM
  KEEP_AT=""; KEEP_STATE_AT=""
fi
SYNC_MIN=${SYNC_MIN:-120}
RESET=${RESET:-0}  # 1 = discard a local/HF checkpoint of this run and start over
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start $RUN ($STEPS steps); $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]>=1.5,<2.0"  # transformers 5.9 needs <2.0 (a restart would otherwise keep 2.x)
# 進み具合: 10 分ごとに小さな JSON を HF runs/$RUN/progress.json に置く(準備中から。ページはこれを写して表示する)
hf download "$REPO" code/werni/progress.py --repo-type dataset --local-dir $W/boot -q
mkdir -p $W/out/$RUN
( while true; do python $W/boot/code/werni/progress.py $RUN $W/out/$RUN $W/onstart.log $W/progress.json 2>>$W/progress.err \
    && hf upload "$REPO" $W/progress.json "runs/$RUN/progress.json" --repo-type dataset -q >/dev/null 2>&1; sleep 600; done ) &
PROG_PID=$!
pip uninstall -y -q torchvision torchaudio  # built for the image torch; transformers fails to import them with the newer torch
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
# xet 経由だと欧州の機で毎秒数 MB に落ちた(ロシア・オランダ)。取得は従来の HTTP で、並列を増やして取る
export HF_HUB_DISABLE_XET=${DL_NO_XET:-1}
# 学習ファイルは全部そろえずに始める: まずコード・初期重み・dev だけ。学習ファイルは再開位置を見てから、いま要る分を先に取る
hf download "$REPO" --repo-type dataset --local-dir $W/hf --max-workers 16 --include "$CODE" --include "code/werni/hf_prune.py" \
  --include "code/werni/data_order.py" --include "$DATA/dev-*.jsonl.gz" --include "$INIT" || exit 1
python -c "from huggingface_hub import HfApi; import sys; print('\\n'.join(sorted(f.split('/')[-1] for f in HfApi().list_repo_files('$REPO', repo_type='dataset') if f.startswith('$DATA/train-') and f.endswith('.jsonl.gz'))))" > $W/names.txt || exit 1
echo "[onstart] $(wc -l < $W/names.txt) training files on HF"
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
touch $W/code/nul
O=$W/out/$RUN; [ "$RESET" = 1 ] && rm -rf $O
mkdir -p $O
# 別の機で枝を続けるとき(12/9、d1500k)は、枝の保存が HF にあればそちらから続ける(本線の分かれ目から始め直さない)
if [ -n "$BRANCH_FROM" ] && [ ! -f $O/train_state.pt ] && [ ! -f $O/started ] && python -c "import sys; from huggingface_hub import HfApi; sys.exit(0 if HfApi().file_exists('$REPO', 'runs/$RUN/train_state.pt', repo_type='dataset') else 1)"; then
  echo "[onstart] branch $RUN already has a checkpoint on HF; continuing it"; touch $O/started
fi
if [ -n "$BRANCH_FROM" ] && [ ! -f $O/train_state.pt ] && [ ! -f $O/started ]; then
  HF_HUB_DISABLE_XET=${DL_NO_XET:-1} hf download "$REPO" --repo-type dataset --local-dir $W/hfrun --include "runs/$MAIN_RUN/step$BRANCH_FROM-train_state.pt" -q || exit 1
  mv $W/hfrun/runs/$MAIN_RUN/step$BRANCH_FROM-train_state.pt $O/train_state.pt || exit 1; rm -rf $W/hfrun
  echo "[onstart] branch $RUN from $MAIN_RUN step $BRANCH_FROM, lr to 0 by step $STEPS"; touch $O/started
fi
if [ ! -f $O/train_state.pt ] && [ "$RESET" != 1 ]; then
  hf download "$REPO" --repo-type dataset --local-dir $W/hfrun --include "runs/$RUN/train_state.pt" --include "runs/$RUN/pos.json" \
    --include "runs/$RUN/*.log" --include "runs/$RUN/DONE" -q 2>/dev/null
  if [ -f $W/hfrun/runs/$RUN/train_state.pt ] && [ ! -f $W/hfrun/runs/$RUN/DONE ]; then
    echo "[onstart] taking the last checkpoint from HF runs/$RUN"; cp $W/hfrun/runs/$RUN/* $O/
  fi
  rm -rf $W/hfrun
fi
[ -f $O/train.log ] && cat $O/train.log >> $O/train-before-restart.log && : > $O/train.log
NW=$(( $(nproc) - 2 ));  # 32 コアの機でも 30 ワーカー(途中でワーカー数が変わるとファイルの受け持ちがずれる)
 [ $NW -gt $WORKERS ] && NW=$WORKERS; [ $NW -lt 4 ] && NW=4
[ $NW -lt $WORKERS ] && echo "[onstart] WARNING: only $NW workers (want $WORKERS): the shards are not split evenly"
# 取り寄せる順: 各ワーカーがいま読むファイル → 次のファイル → ...(tools/vast/data_order.py、train_werni.py と同じ規則)
POS=-; [ -f $O/pos.json ] && POS=$O/pos.json || { [ -f $O/train_state.pt ] && POS=$O/train_state.pt; }
python $W/hf/code/werni/data_order.py $W/names.txt $NW $SEED $POS > $W/order.txt || cp $W/names.txt $W/order.txt
fetch() { local inc=(); for n in "$@"; do inc+=(--include "$DATA/$n"); done
  for t in 1 2 3 4 5; do hf download "$REPO" --repo-type dataset --local-dir $W/hf --max-workers 16 "${inc[@]}" -q >/dev/null 2>&1 && return 0; sleep 30; done; return 1; }
mapfile -t ORDER < $W/order.txt
fetch "${ORDER[@]:0:$NW}" || exit 1
echo "[onstart] $(date -u) first $NW data files here; the other $(( ${#ORDER[@]} - NW )) come in the background"
( for ((i = NW; i < ${#ORDER[@]}; i += 8)); do fetch "${ORDER[@]:i:8}" || echo "[onstart] fetch failed ${ORDER[*]:i:8}"; done
  echo "[onstart] $(date -u) all $(ls $W/hf/$DATA/train-*.jsonl.gz | wc -l) data files here" ) &
FETCH_PID=$!
sync_up() {
  cp $W/onstart.log $O/
  if hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --exclude "*.tmp" --commit-message "$RUN sync" -q; then
    python $W/hf/code/werni/hf_prune.py "$REPO" --yes || echo "[onstart] prune failed $(date -u)"
  else
    echo "[onstart] upload failed $(date -u)"; return 1
  fi
}
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
echo "[onstart] $(date -u) training with $NW workers"
# the base model (sbintuitions/modernbert-ja-310m) is fetched from HF at start: without xet too (EU hosts)
( cd $W/code && HF_HUB_DISABLE_XET=${DL_NO_XET:-1} PYTHONIOENCODING=utf-8 python tools/train_werni.py --data $W/hf/$DATA --file-list $W/names.txt --out $O \
    --steps $STEPS --batch $BATCH --seed $SEED --lr $LR --init $W/hf/$INIT --head-lr $HEAD_LR --draft-bias 10 --noisy-draft 0.3 \
    --workers $NW --ema 0.9998 --eval-every 5000 --save-every 5000 ${KEEP_AT:+--keep-at $KEEP_AT} ${KEEP_STATE_AT:+--keep-state-at $KEEP_STATE_AT} --resume \
    --ctx-tokens 48 --ctx-chars 64 --score-reg 1e-4 --max-reading 20 --split-long --juu-var $JUU_VAR \
    --warmup $WARMUP --schedule wsd --decay-start $DECAY_START --decay-shape sqrt ${READ_VAR:+--read-var $READ_VAR} ${SOFT_PAIRS:+--soft-pairs $SOFT_PAIRS} \
    >> $O/train.log 2>&1; echo "exit $? $(date -u)" > $O/EXIT ) &
TRAIN_PID=$!
# 同期の時計は再起動をまたいで持ち越す(印のファイルは $W に残る)。入札で 15〜30 分ごとに止められる機では、
# 起動ごとに SYNC_MIN を数え直すと一度も同期されなかった(run-33、12/7)。5 分ごとに見て、前の同期から
# SYNC_MIN 分たち、その後に保存した train_state があれば上げる。
( m=$W/synced.mark; [ -f $m ] || touch -d @0 $m
  while sleep 300; do [ -f $O/EXIT ] && break
    if [ $O/train_state.pt -nt $m ] && [ $(( $(date +%s) - $(stat -c %Y $m) )) -ge $((SYNC_MIN * 60)) ]; then
      touch $m.new; sync_up && mv $m.new $m
    fi
  done ) &
SYNC_PID=$!
( while sleep 300; do echo "[$RUN] $(grep -E '^[0-9]+/|dev|再開' $O/train.log | tail -1)"; nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader; done ) &
MON_PID=$!
wait $TRAIN_PID
kill $SYNC_PID $MON_PID $FETCH_PID 2>/dev/null
if grep -q "^exit 0 " $O/EXIT; then
  rm -f $O/train_state.pt  # finished: the resume file is not needed (and is the largest file)
  sync_up
  cp $O/EXIT $O/DONE; hf upload "$REPO" $O/DONE "runs/$RUN/DONE" --repo-type dataset -q
else  # a crash leaves no DONE, so a restart resumes
  sync_up
  hf upload "$REPO" $O/EXIT "runs/$RUN/FAILED" --repo-type dataset -q
fi
echo "[onstart] $(date -u) $RUN $(cat $O/EXIT) ALL DONE"
kill $PROG_PID 2>/dev/null; python $W/boot/code/werni/progress.py $RUN $O $W/onstart.log $W/progress.json \
  && hf upload "$REPO" $W/progress.json "runs/$RUN/progress.json" --repo-type dataset -q

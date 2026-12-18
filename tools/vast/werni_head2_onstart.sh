#!/bin/bash
# vast.ai onstart script: 補正の頭（同音異義語辞書 v1.4 の紛らわしい語）を学習し終えた本体で作る。
# 1) cajal-v2 の学習ファイル（Cajal 90・組の文 b 30・掘った文 m 30）から辞書の語の用例を集める（語ごとに最大 CAP、dev は DEV_CAP）
# 2) 本体（INIT、固定）に通して区間の両端のベクトルを取り出す（GPU）
# 3) 読みごとの分類器を学習し、dev の組の判定で測る（CPU）
# 結果は HF runs/$RUN/（train.raw.npy 以外）、終わりの印 runs/$RUN/DONE、失敗は FAILED。
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
INIT=${INIT:-runs/run-33/ema.pt}
CODE=${CODE:-code/werni/werni-head2-code.tar.gz}
RUN=${RUN:-head-r2}
CAP=${CAP:-256}; DEV_CAP=${DEV_CAP:-64}; CS=${CS:-"3"}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
NPROC=$(nproc)
echo "[head] $(date -u) start; $NPROC cores"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
export HF_HUB_DISABLE_XET=1
O=$W/out/$RUN; mkdir -p $O
fail() { echo "[head] FAILED: $1"; cp $W/onstart.log $O/; date -u > $O/FAILED; hf upload "$REPO" $O "runs/$RUN" --repo-type dataset -q; sleep infinity; }
pip install -q -U "huggingface_hub>=1.5,<2.0"
pip uninstall -y -q torchvision torchaudio
for t in 1 2 3; do pip install -q --retries 10 --timeout 60 --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4 scikit-learn && break; done
python -c "import torch, transformers, sklearn; print('[head] torch', torch.__version__, torch.cuda.is_available())" || fail pip
INITDIR=$(dirname $INIT)
for t in 1 2 3 4 5; do
  hf download "$REPO" --repo-type dataset --local-dir $W/hf --max-workers 16 -q --include "$CODE" \
    --include "cajal-v2/train-*.jsonl.gz" --include "cajal-v2/dev-0000.jsonl.gz" \
    --include "$INIT" --include "$INITDIR/*.json" --include "$INITDIR/*.txt" && break; sleep 60
done
ls $W/hf/cajal-v2/train-*.jsonl.gz | wc -l
rm -rf $W/code; mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || fail code
touch $W/code/nul
DICT=$W/code/homophone_dict_v1.4.json
echo "[head] $(date -u) mine with $NPROC processes"
mkdir -p $W/mine
ls $W/hf/cajal-v2/train-*.jsonl.gz | xargs -P $NPROC -I{} sh -c \
  'b=$(basename {} .jsonl.gz); [ -f '$W'/mine/$b.pkl ] || PYTHONIOENCODING=utf-8 python '$W'/code/tools/cajal/head_mine.py '$DICT' {} '$CAP' '$W'/mine/$b.pkl'
PYTHONIOENCODING=utf-8 python $W/code/tools/cajal/head_mine.py $DICT $W/hf/cajal-v2/dev-0000.jsonl.gz $DEV_CAP $W/mine/dev.part || fail mine-dev
( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/head_merge.py $DICT $CAP $W/mine/head-train $W/mine/train-*.pkl ) || fail merge
( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/head_merge.py $DICT $DEV_CAP $W/mine/head-dev $W/mine/dev.part ) || fail merge-dev
cp $W/mine/head-train-cnt.pkl $W/mine/head-dev-cnt.pkl $O/
export OMP_NUM_THREADS=1
NW=$(( NPROC - 2 )); [ $NW -gt 30 ] && NW=30; [ $NW -lt 4 ] && NW=4
ulimit -n 1048576 2>/dev/null || ulimit -n $(ulimit -Hn)
for P in dev train; do
  if [ -f $O/$P.raw.npy ] && [ -f $O/$P.meta.json ]; then echo "[head] features $P already done"; continue; fi
  echo "[head] $(date -u) features $P with $NW workers"
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/head_feats.py $W/hf/$INIT $W/mine/head-$P.pkl $O/$P --device cuda --workers $NW --batch 128 ) || fail feats-$P
done
# 分類器は読みごとに 1 プロセス 1 スレッドで並べる(BLAS のスレッドを掛け合わせると数千本になり進まない)
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
for C in $CS; do
  echo "[head] $(date -u) fit C=$C"
  ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/head_fit.py $O $O/head-train-cnt.pkl --C $C --workers $NPROC ) || fail fit
done
cp $W/onstart.log $O/
date -u > $O/DONE
for t in 1 2 3 4 5; do
  hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --commit-message "$RUN" --exclude "train.raw.npy" -q && break; sleep 120
done
echo "[head] $(date -u) all done"
sleep infinity

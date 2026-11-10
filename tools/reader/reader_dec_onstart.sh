#!/bin/bash
# vast.ai onstart: 読みモデルの decoder 版の試し。小さい decoder を 2 万文(Claude の読み)で追加学習し、評価文の読みを生成する。
# 重みは保存しない(予測と結果だけを HF runs/$RUN/<名前>/ に上げる)。PLaMo は参考実験で、出力は学習データに入れない。
# vast のアカウント環境変数 HF_TOKEN(非公開リポジトリに書ける)が要る。
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
RUN=${RUN:-reader-dec2}
JOBS=${JOBS:-"s3P|sbintuitions/sarashina2.2-3b|--lora 64 --lr 2e-4 --bs 32 --pre @D/silver-180k.jsonl --lr2 1e-4 s1P|sbintuitions/sarashina2.2-1b|--lora 64 --lr 2e-4 --bs 32 --pre @D/silver-180k.jsonl --lr2 1e-4"}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start $RUN; $(nproc) cores"; nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 sentencepiece protobuf accelerate numba peft
python -c "import torch, transformers; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__, torch.cuda.is_available())" || exit 1
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/reader/*" || exit 1
O=$W/out; mkdir -p $O; rm -f $O/DONE
sync_up() { cp $W/onstart.log $O/; hf upload "$REPO" $O "runs/$RUN" --repo-type dataset --commit-message "$RUN sync" -q || echo "[onstart] upload failed"; }
IFS=' ' read -ra parts <<< "$JOBS"; i=0
while [ $i -lt ${#parts[@]} ]; do
  IFS='|' read -r name base args <<< "${parts[$i]}"; i=$((i+1))
  while [ $i -lt ${#parts[@]} ] && [[ "${parts[$i]}" != *"|"* ]]; do args="$args ${parts[$i]}"; i=$((i+1)); done
  args=${args//@D/$W/hf/code/reader}
  echo "[onstart] $(date -u) job $name $base $args"
  PYTHONIOENCODING=utf-8 python $W/hf/code/reader/dec_train.py $W/hf/code/reader/reading-20k.jsonl $O/$name --base $base $args --lattice $W/hf/code/reader/test-lattice.jsonl > $O/$name.log 2>&1
  echo "[onstart] $name exit $?"; tail -2 $O/$name.log | cut -c1-600
  rm -rf ~/.cache/huggingface/hub/models--*   # 次のモデルのために場所を空ける
  sync_up
done
echo "done $(date -u)" > $O/DONE; sync_up
echo "[onstart] $(date -u) all done"

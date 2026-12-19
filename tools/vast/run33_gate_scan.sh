#!/bin/bash
# vast.ai onstart script: word-level confusion scan (tools/cajal/scan_errors.py) for the run-33 gates.
# Scans each model in MODELS ("<run>/<weights>:<name> ...") on the first DOCS documents of cajal-v2/dev-0000
# (P processes sharing one GPU, each takes every P-th document) and uploads runs/run-33-gate/scan-<name>/.
# A scan that already exists on HF is skipped, so werni-d4 is scanned once and reused at later gates.
# Restart-safe: scan_errors.py resumes from its part files. Writes runs/run-33-gate/DONE-<GATE> at the end.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
GATE=${GATE:-d500k}
MODELS=${MODELS:-"v1-cj1-5000k/ema.pt:d4 run-33-d500k/ema.pt:d500k"}
P=${P:-8}; DOCS=${DOCS:-28000}
# HEADS（HF のパス、例 runs/head-r2/heads-C3.pkl）があれば補正の頭を HEAD_ALPHA の強さで足して走査する
HEADS=${HEADS:-}; HEAD_ALPHA=${HEAD_ALPHA:-0.25}; HEAD_KEEP=${HEAD_KEEP:-0}
W=/workspace; mkdir -p $W && cd $W
exec > >(tee -a $W/scan.log) 2>&1
echo "[scan] $(date -u) start gate=$GATE models=$MODELS P=$P docs=$DOCS"
export HF_HUB_DISABLE_XET=1
pip install -q -U "huggingface_hub>=1.5,<2.0"
pip uninstall -y -q torchvision torchaudio
for t in 1 2 3; do pip install -q --retries 10 --timeout 60 --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4 && break; done
python -c "import torch, transformers; print('[scan] torch', torch.__version__, torch.cuda.is_available())" || { echo '[scan] pip failed'; exit 1; }
until hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/werni/werni-scan-code.tar.gz" --include "cajal-v2/dev-0000.jsonl.gz" -q; do sleep 30; done
mkdir -p $W/code && tar -xzf $W/hf/code/werni/werni-scan-code.tar.gz -C $W/code
HOPT=""
if [ -n "$HEADS" ]; then
  until hf download "$REPO" "$HEADS" --repo-type dataset --local-dir $W/hf -q; do sleep 30; done
  HOPT="--heads $W/hf/$HEADS --head-alpha $HEAD_ALPHA"
  [ "$HEAD_KEEP" = 1 ] && HOPT="$HOPT --head-keep-mass"
fi
up() { cp $W/scan.log $W/scan-log.txt; hf upload "$REPO" $W/scan-log.txt runs/run-33-gate/scan-$GATE.log --repo-type dataset -q; }
for m in $MODELS; do
  src=${m%%:*}; name=${m##*:}; run=${src%%/*}; wt=${src#*/}
  if python -c "import sys; from huggingface_hub import HfApi; sys.exit(0 if HfApi().file_exists('$REPO', 'runs/run-33-gate/scan-$name/part-0.json', repo_type='dataset') else 1)"; then
    echo "[scan] $name already on HF, skip"; continue
  fi
  until hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "runs/$run/$wt" --include "runs/$run/*.json" --include "runs/$run/*.txt" -q; do sleep 30; done
  mkdir -p $W/scan/$name; pids=""
  for k in $(seq 0 $((P - 1))); do
    ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/scan_errors.py $W/hf/runs/$run/$wt $W/hf/cajal-v2/dev-0000.jsonl.gz $W/scan/$name/part-$k.json --part $k/$P --max-docs $((DOCS / P)) $HOPT > $W/scan/$name/log-$k 2>&1 ) &
    pids="$pids $!"
  done
  wait $pids
  echo "[scan] $(date -u) $name: $(tail -n 1 $W/scan/$name/log-0)"
  until hf upload "$REPO" $W/scan/$name "runs/run-33-gate/scan-$name" --repo-type dataset -q; do sleep 60; done
  up
done
echo "[scan] $(date -u) ALL DONE"; up
echo done > $W/DONE; hf upload "$REPO" $W/DONE runs/run-33-gate/DONE-$GATE --repo-type dataset -q
sleep infinity

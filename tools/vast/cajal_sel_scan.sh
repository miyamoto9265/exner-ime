#!/bin/bash
# vast.ai onstart script: word-level confusion scan (tools/cajal/scan_errors.py) of the held-out documents with
# v1-dj3-2000k, cj-sel-50 and cj-sel-0 (waits for runs/cj-sel-0/DONE). Results go to runs/cj-sel-scan/<name>/.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
W=/workspace; mkdir -p $W && cd $W
exec > >(tee -a $W/scan.log) 2>&1
echo "[scan] $(date -u) start"
pip install -q -U "huggingface_hub[hf_xet]"
pip uninstall -y -q torchvision torchaudio
for t in 1 2 3; do pip install -q --retries 10 --timeout 60 --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.12.0 transformers==5.9.0 tokenizers==0.22.2 mecab-python3 unidic-lite mozcpy==0.3.0 numpy==2.3.4 && break; done
python -c "import torch, transformers; print('[scan] torch', torch.__version__)" || { echo '[scan] pip failed'; exit 1; }
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "code/werni/werni-sel-code.tar.gz" --include "cajal-sel/scan/*" -q || exit 1
mkdir -p $W/code && tar -xzf $W/hf/code/werni/werni-sel-code.tar.gz -C $W/code && touch $W/code/nul
up() { cp $W/scan.log $W/scan-log.txt; hf upload "$REPO" $W/scan-log.txt runs/cj-sel-scan/scan.log --repo-type dataset -q; }
scan() {  # scan <run> <name>
  hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "runs/$1/ema.pt" --include "runs/$1/*.json" --include "runs/$1/*.txt" -q
  mkdir -p $W/scan/$2; pids=""
  for k in 0 1 2 3 4 5; do
    ( cd $W/code && PYTHONIOENCODING=utf-8 python tools/cajal/scan_errors.py $W/hf/runs/$1/ema.pt $W/hf/cajal-sel/scan/devscan.jsonl.gz $W/scan/$2/part-$k.json --part $k/6 > $W/scan/$2/log-$k 2>&1 ) &
    pids="$pids $!"
  done
  wait $pids
  echo "[scan] $(date -u) $2: $(tail -n 1 $W/scan/$2/log-0)"
  hf upload "$REPO" $W/scan/$2 "runs/cj-sel-scan/$2" --repo-type dataset -q || echo "[scan] upload failed"
  up
}
scan v1-dj3-2000k base
scan cj-sel-50 sel50
for i in $(seq 1 90); do
  hf download "$REPO" runs/cj-sel-0/DONE --repo-type dataset --local-dir $W/hf -q 2>/dev/null && break
  sleep 60
done
scan cj-sel-0 sel0
echo "[scan] $(date -u) ALL DONE"; up

#!/bin/bash
# vast.ai onstart script: rebuild the Cajal step of Cajal v1 shards with the corrected unify rules (CPU only).
# Code bundle: HF code/cajal-build-v1fix.tar.gz (same code and weights as the PC rebuild; README inside).
# Inputs: HF cajal-v1fix-in/train-NNNN.jsonl.gz (reading-annotated Dejerine v3). Outputs: HF cajal-v1fix/train-NNNN.jsonl.gz
# plus stats-train-NNNN.json, uploaded as each shard finishes. Progress log: HF cajal-v1fix-logs/<instance>.log.
# SHARDS: space-separated shard numbers in the order to run (e.g. "0171 0170 ..."). Shards already in cajal-v1fix/ are skipped.
# CHECK: shards whose output is compared with HF cajal-v1fix-ref/ (the PC's output) as soon as they finish; a mismatch
# writes cajal-v1fix-logs/MISMATCH-<shard> and stops all work (the instance then idles until destroyed).
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
CODE=${CODE:-code/cajal-build-v1fix.tar.gz}
SHARDS=${SHARDS:?set SHARDS}
CHECK=${CHECK:-}
ONNX=${ONNX:-1}          # 1 = install onnxruntime (pyopenjtalk-plus then predicts the reading of 何); must match the PC
MEM_PER=${MEM_PER:-2.6}  # GB per process (measured peak 1.9 GB) for choosing how many run at once
TAG=${TAG:-$(hostname)}
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[onstart] $(date -u) start; $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM; shards: $SHARDS"
apt-get update -qq && apt-get install -y -qq build-essential cmake >/dev/null 2>&1
pip install -q -U "huggingface_hub[hf_xet]"
pip install -q --extra-index-url https://download.pytorch.org/whl/cpu torch==2.12.0 || exit 1
pip install -q pyopenjtalk-plus==0.4.1.post10 transformers==5.9.0 tokenizers==0.22.2 mecab==0.996.15 unidic-lite==1.0.8 \
  numpy==2.3.4 sentencepiece==0.2.1 safetensors==0.7.0 || exit 1
[ "$ONNX" = 1 ] && { pip install -q onnxruntime==1.20.1 || exit 1; }
python -c "import torch, transformers, pyopenjtalk, MeCab; print('[onstart] torch', torch.__version__, 'transformers', transformers.__version__)" || exit 1
python -c "import onnxruntime; print('[onstart] onnxruntime', onnxruntime.__version__)" 2>/dev/null || echo "[onstart] no onnxruntime"
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" -q || exit 1
rm -rf $W/code && mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || exit 1
C=$W/code/cajal-build-v1fix
python -c "from huggingface_hub import snapshot_download as s; s('sbintuitions/modernbert-ja-130m')" || exit 1
done_list=$(python -c "
from huggingface_hub import HfApi
print(' '.join(f.split('/')[-1][6:10] for f in HfApi().list_repo_files('$REPO', repo_type='dataset') if f.startswith('cajal-v1fix/train-')))")
todo=""; for s in $SHARDS; do case " $done_list " in *" $s "*) ;; *) todo="$todo $s";; esac; done
echo "[onstart] already done: $done_list"; echo "[onstart] to do:$todo"
inc=""; for s in $CHECK; do inc="$inc --include cajal-v1fix-ref/train-$s.jsonl.gz"; done
[ -n "$inc" ] && { hf download "$REPO" --repo-type dataset --local-dir $W/hf $inc -q || exit 1; }
mkdir -p $W/out
cores=$(nproc); mem=$(free -g | awk '/Mem/{print $2}')
NP=$(python -c "print(max(1, min($cores - 1, int($mem / $MEM_PER))))")
echo "[onstart] $(date -u) running $NP at once"
logup() { cp $W/onstart.log $W/up.log; hf upload "$REPO" $W/up.log "cajal-v1fix-logs/$TAG.log" --repo-type dataset -q >/dev/null 2>&1; }
( while true; do sleep 1200; logup; done ) & HB=$!
one() {
  s=$1; o=$W/out/train-$s.jsonl.gz
  [ -f $W/STOP ] && return 0
  # 再起動で呼ばれたとき: 出力がもう出来ていれば作り直さず、アップロードだけやり直す
  if [ -f $o ] && [ -f $W/out/stats-train-$s.json ] && gzip -t $o 2>/dev/null; then echo "[onstart] $(date -u) reuse $s"; up $s; return 0; fi
  # 入力は PC から順に上がってくるので、無ければ 1 分おきに最大 3 時間待つ
  i=$W/hf/cajal-v1fix-in/train-$s.jsonl.gz
  for t in $(seq 180); do
    [ -f $i ] && break
    hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "cajal-v1fix-in/train-$s.jsonl.gz" -q >/dev/null 2>&1
    [ -f $i ] || sleep 60
  done
  [ -f $i ] || { echo "[onstart] $(date -u) NO INPUT $s"; return 0; }
  python $C/cajal_shard.py $W/hf/cajal-v1fix-in/train-$s.jsonl.gz $o > $W/out/log-$s.txt 2>&1 || { echo "[onstart] $(date -u) FAILED $s"; tail -5 $W/out/log-$s.txt; return 0; }
  case " $CHECK " in *" $s "*)
    # 文書ごとに比べ、違う文書が 0.1% を超えたら止める(CPU の違いで読み分けモデルの境目の判定がまれに変わりうる)
    if python -c "
import gzip,sys
a=gzip.open('$o','rt').read().splitlines(); b=gzip.open('$W/hf/cajal-v1fix-ref/train-$s.jsonl.gz','rt').read().splitlines()
d=sum(x!=y for x,y in zip(a,b))+abs(len(a)-len(b))
print('[onstart] CHECK $s docs', len(a), len(b), 'differing', d)
sys.exit(0 if d <= len(b)*0.001 else 1)"; then echo "[onstart] $(date -u) CHECK $s matches the PC output"
    else
      echo "[onstart] $(date -u) CHECK $s DIFFERS from the PC output; stopping"; touch $W/STOP
      echo x > $W/mm; hf upload "$REPO" $W/mm "cajal-v1fix-logs/MISMATCH-$s" --repo-type dataset -q; pkill -f cajal_shard.py; pkill -f build_data.py
      return 0
    fi;;
  esac
  up $s
}
# 出力と stats を 1 コミットで上げる（HF のコミット数の上限に当たりにくくする）。失敗したら最大約 2 時間待ちながらやり直す
up() {
  s=$1; o=$W/out/train-$s.jsonl.gz; d=$W/up-$s; rm -rf $d; mkdir -p $d
  ln $o $d/train-$s.jsonl.gz; ln $W/out/stats-train-$s.json $d/stats-train-$s.json
  for t in 1 2 3 4 5 6 7 8; do
    hf upload "$REPO" $d cajal-v1fix --repo-type dataset -q >/dev/null 2>&1 && { rm -rf $d; echo "[onstart] $(date -u) done $s ($(du -h $o | cut -f1))"; return 0; }
    sleep $((t * 120))
  done
  echo "[onstart] $(date -u) UPLOAD FAILED $s"
}
export -f one up; export W C REPO CHECK
printf "%s\n" $todo | xargs -P $NP -I{} bash -c 'one {}'
kill $HB
if [ -f $W/STOP ]; then echo "[onstart] $(date -u) stopped"; else echo "[onstart] $(date -u) ALL DONE"; echo ok > $W/ok; hf upload "$REPO" $W/ok "cajal-v1fix-logs/DONE-$TAG" --repo-type dataset -q; fi
logup
sleep infinity

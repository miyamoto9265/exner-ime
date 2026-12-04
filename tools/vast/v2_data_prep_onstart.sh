#!/bin/bash
# vast.ai onstart script (CPU only): make the training data of v2-cj1-10m from the rebuilt Cajal v1 shards.
#   1. HF cajal-v1fix/train-0082..0171 (Cajal step rebuilt with the corrected unify rules) get the homophone
#      misuse fixes (tools/cajal/apply_misuse.py, fix lists in HF $FIXES/*.jsonl.gz).
#   2. The pair sentences are counted on the fixed shards and planned (tools/cajal/pair_boost.py count/plan,
#      dictionary v1.4, same amount per reading group). Then 30 boost files are built, one from every 3rd shard
#      group so that each of 30 training workers gets 3 Cajal shards + 1 boost file.
#   3. Everything goes to HF $OUT/: train-0082..0171 (fixed), train-b000..b029 (boost), dev-0000 (from cajal-v1),
#      plus stats (MISUSE.json, counts.json, plan.json, BOOST-*.json). Then $OUT-logs/DONE.
# Code bundle: HF code/v2-data-prep.tar.gz (tools/cajal/{apply_misuse,pair_boost}.py, homophone_dict_v1.4.json).
# Needs HF_TOKEN (write access to the private dataset repo) in the vast account env.
set -u
REPO=${HF_REPO:-miyamoto9265/exner-broca-train}
CODE=${CODE:-code/v2-data-prep.tar.gz}
FIXES=${FIXES:-misuse-fixes}
OUT=${OUT:-cajal-v2}
PER_GROUP=${PER_GROUP:-8000}
NB=30
W=${WORKDIR:-/workspace}; mkdir -p $W && cd $W
exec > >(tee -a $W/onstart.log) 2>&1
echo "[prep] $(date -u) start; $(nproc) cores; $(free -g | awk '/Mem/{print $2}') GB RAM; $(df -h $W | tail -1)"
logup() { cp $W/onstart.log $W/up.log; hf upload "$REPO" $W/up.log "$OUT-logs/prep.log" --repo-type dataset -q >/dev/null 2>&1; }
fail() { echo "[prep] $(date -u) FAILED: $1"; logup; echo x > $W/f; hf upload "$REPO" $W/f "$OUT-logs/FAILED" --repo-type dataset -q; sleep infinity; }
pip install -q -U "huggingface_hub[hf_xet]" || fail pip
hf download "$REPO" --repo-type dataset --local-dir $W/hf --include "$CODE" --include "$FIXES/*" \
  --include "cajal-v1fix/train-*.jsonl.gz" --include "cajal-v1/dev-*.jsonl.gz" -q || fail download
n=$(ls $W/hf/cajal-v1fix/train-*.jsonl.gz | wc -l); echo "[prep] $(date -u) downloaded $n shards, $(ls $W/hf/$FIXES | wc -l) fix files"
[ "$n" = 90 ] || fail "expected 90 shards, got $n"
rm -rf $W/code && mkdir -p $W/code && tar -xzf $W/hf/$CODE -C $W/code || fail untar
C=$W/code
D=$W/out/$OUT; rm -rf $W/out $W/st $W/b; mkdir -p $D $W/st  # 再起動のときは前の途中の出力を消して作り直す
# 1. 誤用の修正（修正一覧を 1 つにまとめ、シャードごとに並列で当てる）
cat $W/hf/$FIXES/*.jsonl.gz > $W/fixes.jsonl.gz
ls $W/hf/cajal-v1fix/train-*.jsonl.gz | xargs -P $(nproc) -I{} sh -c \
  'b=$(basename {}); python3 '$C'/tools/cajal/apply_misuse.py '$W'/fixes.jsonl.gz {} '$D'/$b 2> '$W'/st/misuse-$b.json' || fail misuse
python3 - $W/st $D <<'EOF' || fail misuse-stats
import json, glob, sys, os
rows = [json.loads(open(p).read().strip().splitlines()[-1]) for p in sorted(glob.glob(sys.argv[1] + "/misuse-*.json"))]
tot = {k: sum(r[k] for r in rows) for k in ("fixes", "applied", "from_mismatch", "not_found")}
print("[prep] misuse", tot, flush=True)
json.dump({"total": tot, "shards": rows}, open(os.path.join(sys.argv[2], "MISUSE.json"), "w"), ensure_ascii=False)
if tot["fixes"] == 0 or tot["applied"] < 0.95 * tot["fixes"]:
    sys.exit("too few fixes applied")
EOF
echo "[prep] $(date -u) misuse fixes applied"; logup
# 2. 組の文を数えて（シャードごとに並列）、まとめて量を決める
P=$C/tools/cajal/pair_boost.py; DICT=$C/homophone_dict_v1.4.json
ls $D/train-*.jsonl.gz | xargs -P $(nproc) -I{} sh -c \
  'python3 '$P' count '$W'/st/c-$(basename {} .jsonl.gz).json {} --pairs '$DICT' 2>/dev/null' || fail count
python3 - $W/st $D/counts.json <<'EOF' || fail merge
import json, glob, collections, sys
fs = sorted(glob.glob(sys.argv[1] + "/c-*.json")); cnt = collections.defaultdict(collections.Counter); base = None
for p in fs:
    d = json.load(open(p, encoding="utf-8")); base = base or d
    for r, c in d["counts"].items(): cnt[r].update(c)
assert len(fs) == 90, len(fs)
base["counts"] = cnt; base["files"] = len(fs)
json.dump(base, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False)
EOF
python3 $P plan $D/counts.json $D/plan.json --per-group $PER_GROUP --holdout 0.2 --seed 1 || fail plan
# 3. 組の文のファイルを 30 個（ワーカー w は Cajal の w, w+30, w+60 番目と boost の w 番目を読む。入力も同じ組で作る）
mkdir -p $W/b
shards=($(ls $D/train-*.jsonl.gz)); pids=""
for k in $(seq 0 $((NB - 1))); do
  ( python3 $P build $D/plan.json $W/b/$k ${shards[$k]} ${shards[$((k + 30))]} ${shards[$((k + 60))]} --files 1 2> $W/st/build-$k.log \
    && mv $W/b/$k/boost-0000.jsonl.gz $D/train-b$(printf %03d $k).jsonl.gz && mv $W/b/$k/BOOST.json $D/BOOST-b$(printf %03d $k).json ) &
  pids="$pids $!"
done
wait $pids  # 引数なしの wait は exec > >(tee) も待って止まる
nb=$(ls $D/train-b*.jsonl.gz | wc -l); [ "$nb" = $NB ] || fail "built $nb boost files"
python3 - $D <<'EOF'
import json, glob, sys, collections
s = collections.Counter()
for p in glob.glob(sys.argv[1] + "/BOOST-*.json"): s.update(json.load(open(p))["stats"])
print("[prep] boost", dict(s), flush=True)
EOF
cp $W/hf/cajal-v1/dev-0000.jsonl.gz $D/ || fail dev
echo "[prep] $(date -u) built; $(du -sh $D | cut -f1)"; logup
for t in 1 2 3 4 5 6; do
  hf upload "$REPO" $D "$OUT" --repo-type dataset --commit-message "$OUT: training data of v2-cj1-10m" -q && break
  echo "[prep] upload failed ($t)"; sleep $((t * 300))
done
python3 -c "
from huggingface_hub import HfApi
fs=[f for f in HfApi().list_repo_files('$REPO', repo_type='dataset') if f.startswith('$OUT/train-')]
print('[prep] on HF:', len(fs)); assert len(fs) == 120" || fail "upload check"
echo "[prep] $(date -u) ALL DONE"; logup
echo ok > $W/ok; hf upload "$REPO" $W/ok "$OUT-logs/DONE" --repo-type dataset -q
sleep infinity

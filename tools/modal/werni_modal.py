"""Werni の学習を Modal で回す（vast.ai の werni_main3_onstart.sh を Modal 向けに移したもの）。

仕組み
- 置き場は Modal Volume「exner-werni」（/vol）。学習データ・コード・初期重み・各 run の出力はすべてここ。
  学習が train_state.pt（--save-every 歩ごと、既定 5,000 歩）を書くたびに Volume を commit するので、
  落ちても・止められても、最後の 5,000 歩区切りから続けられる。
- Modal の 1 呼び出しは最長 24 時間。そこで 1 区間（segment）を SEGMENT_H 時間（既定 23 時間）で区切る:
  その時間を過ぎたら次の train_state.pt の保存を待って学習を止め、Volume を commit し、
  同じ関数を自分で spawn して続きを走らせる（区間の鎖）。
  途中で落ちた・機械が取り上げられたときは Modal の retries が同じ区間をやり直し、--resume で続く。
- HF（miyamoto9265/exner-broca-train）とのやり取りは 2 通り:
  * Modal Secret「hf-exner」（HF_TOKEN）があれば、Modal 側で足りないデータを HF から取り、
    重みとログを runs/<RUN>/ に sync_min 分ごとと終了時に上げ（train_state.pt は区間の切れ目だけ）、終わりに DONE を置く。
    Volume に train_state が無く HF runs/<RUN>/train_state.pt があれば、そこから再開する（vast からの乗り換え）。
  * HF_TOKEN が空のときは、HF に読める手元（cloud スレッド）から `seed` で Volume に入れる。

使い方（リポジトリの根から。modal は profile miyamoto9265 で設定済みのこと）
  # 1) 置き場の準備（手元で HF から取り、Volume に入れる。Secret があれば省略可）
  modal run tools/modal/werni_modal.py::seed --data dejerine-v3-alpha --shards 0-19 \
      --init runs/v2-dj3-25k/last.pt
  # 2) アプリを置く（区間の鎖を spawn で続けるため deploy が要る）
  modal deploy tools/modal/werni_modal.py
  # 3) 学習を始める（すぐ戻る。進み具合は status か Modal のダッシュボード）
  modal run tools/modal/werni_modal.py::start --run v1-dj3-xxxk --steps 1000000 --init runs/v2-dj3-25k/last.pt
  modal run tools/modal/werni_modal.py::status --run v1-dj3-xxxk
  modal run tools/modal/werni_modal.py::stop --run v1-dj3-xxxk     # 次の保存で止める（重みは残る）
  # 区間の長さは start の --segment-h（既定 23 時間）
  # 4) 重みを手元へ
  modal volume get exner-werni runs/v1-dj3-xxxk/ema.pt .

GPU は環境変数 WERNI_GPU（deploy 時に効く、カンマ区切りで左から優先、既定 L4,A10G）、CPU は WERNI_CPU（既定 8）。
"""
import json
import os
import shutil
import subprocess
import time

import modal

APP = "exner-werni"
VOL_NAME = "exner-werni"
REPO = "miyamoto9265/exner-broca-train"
GPU = os.environ.get("WERNI_GPU", "L4,A10G").split(",")  # 左から優先。空きが無いと右の GPU で動く
CPU = float(os.environ.get("WERNI_CPU", "8"))
MEM = int(os.environ.get("WERNI_MEM", "32768"))
V = "/vol"

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("build-essential")
    .pip_install(
        "torch==2.12.0", "transformers==5.9.0", "tokenizers==0.22.2", "mecab-python3", "unidic-lite",
        "mozcpy==0.3.0", "numpy==2.3.4", "huggingface_hub[hf_xet]",
        extra_index_url="https://download.pytorch.org/whl/cu126",
    )
    # HF の cache は Volume に置かない（開いたままのログで vol.reload が失敗する）
    .env({"HF_HOME": "/root/hf-cache", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
)
vol = modal.Volume.from_name(VOL_NAME, create_if_missing=True)
ctl = modal.Dict.from_name("exner-werni-ctl", create_if_missing=True)  # 止める合図（run 名 → True）
app = modal.App(APP, image=image)
secrets = [modal.Secret.from_name("hf-exner")]  # HF_TOKEN（exner-broca-train 書き込み可）。
# 注意: Modal の object をここで環境変数により出し分けると、コンテナ内で数が合わず起動に失敗する。


# ---------- Modal 側 ----------

def _hf_files(token, patterns):
    from huggingface_hub import snapshot_download
    snapshot_download(REPO, repo_type="dataset", local_dir=f"{V}/hf", allow_patterns=patterns, token=token)


def _log(o, msg):
    line = f"[modal] {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}Z {msg}"
    print(line, flush=True)
    with open(f"{o}/modal.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _reached_end(o, steps):
    """train.log に最後の歩が出ていれば True（区間の終わりと学習の終わりが重なったとき、止めずに終わらせる）。"""
    try:
        log = open(f"{o}/train.log", encoding="utf-8", errors="replace").read()
    except Exception:
        return False
    return f"{steps}/{steps} " in log or "\nwrote " in log


def _sync_hf(o, run, token, state=False, skip=()):
    """出力を HF runs/<run>/ に上げる。train_state.pt（約 5GB）は state=True のときだけ。
    Modal の外向き通信は 0.04 USD/GB で、5GB を毎回上げると 1 回 0.2 USD かかるため。"""
    from huggingface_hub import HfApi
    try:
        HfApi(token=token).upload_folder(folder_path=o, path_in_repo=f"runs/{run}", repo_id=REPO,
                                         repo_type="dataset", ignore_patterns=["*.tmp"] + list(skip) + ([] if state else ["train_state.pt"]),
                                         commit_message=f"{run} sync (modal)")
        return True
    except Exception as e:  # 上げ損ねても学習は続ける
        _log(o, f"HF upload failed: {e!r}")
        return False


@app.function(gpu=GPU, cpu=CPU, memory=MEM, volumes={V: vol}, secrets=secrets, timeout=24 * 3600,
              retries=modal.Retries(max_retries=3, initial_delay=60.0, backoff_coefficient=2.0),
              single_use_containers=True)  # 区間ごとに新しいコンテナ（前の区間のファイルを持ち越さない）
def segment(cfg: dict, seg_no: int = 1):
    run = cfg["run"]
    o = f"{V}/runs/{run}"
    os.makedirs(o, exist_ok=True)
    token = os.environ.get("HF_TOKEN") or None
    vol.reload()
    if os.path.exists(f"{o}/DONE"):
        _log(o, "DONE があるので何もしない")
        return "done"
    if ctl.get(run, False):
        _log(o, "止める合図があるので始めない")
        return "stopped"
    # 設定は最初の区間で固定（ワーカー数が変わると読んだ位置の再開がずれる）。
    # reset は start ごとの nonce で 1 回だけ効く（retries や次の区間では消さない）。
    cpath = f"{o}/modal_cfg.json"
    old = json.load(open(cpath)) if os.path.exists(cpath) else None
    if cfg.get("reset") and (old is None or old.get("nonce") != cfg.get("nonce")):
        for f in os.listdir(o):
            os.remove(os.path.join(o, f))
        old = None
    if old is not None:
        cfg = {**old, "run": run}
    else:
        json.dump(cfg, open(cpath, "w"), ensure_ascii=False, indent=1)
    segment_h = float(cfg.get("segment_h", 23))
    data, init = cfg["data"], cfg.get("init") or ""
    # 足りないものを HF から（Secret があるとき）
    if token:
        pats = []
        if not os.path.exists(f"{V}/hf/{cfg['code']}"):
            pats.append(cfg["code"])
        if not (os.path.isdir(f"{V}/hf/{data}") and os.listdir(f"{V}/hf/{data}")):
            pats += [f"{data}/train-*.jsonl.gz", f"{data}/dev-*.jsonl.gz", f"{data}/*.json"]
        if init and not os.path.exists(f"{V}/hf/{init}"):
            pats.append(init)
        if pats:
            _log(o, f"HF から取得 {pats}")
            _hf_files(token, pats)
        if not os.path.exists(f"{o}/train_state.pt"):
            from huggingface_hub import HfApi
            names = HfApi(token=token).list_repo_files(REPO, repo_type="dataset")
            if f"runs/{run}/train_state.pt" in names and f"runs/{run}/DONE" not in names:
                _log(o, f"HF runs/{run} の train_state.pt から再開する")
                _hf_files(token, [f"runs/{run}/*"])
                for f in os.listdir(f"{V}/hf/runs/{run}"):
                    shutil.move(f"{V}/hf/runs/{run}/{f}", f"{o}/{f}")
        vol.commit()
    # コードを展開
    code = "/root/code"
    shutil.rmtree(code, ignore_errors=True)
    os.makedirs(code)
    subprocess.run(["tar", "-xzf", f"{V}/hf/{cfg['code']}", "-C", code], check=True)
    open(f"{code}/nul", "w").close()
    dd = "/root/data"
    os.makedirs(dd, exist_ok=True)
    # .json は Cajal の長さの重み(cajal_weights.json)など、データの横に置く設定
    shards = sorted(f for f in os.listdir(f"{V}/hf/{data}") if f.endswith(".jsonl.gz") or (f.endswith(".json") and not f.startswith("stats-")))
    for f in shards:
        if not os.path.exists(f"{dd}/{f}"):
            os.symlink(f"{V}/hf/{data}/{f}", f"{dd}/{f}")
    if os.path.exists(f"{o}/train.log"):
        with open(f"{o}/train-before-restart.log", "ab") as a, open(f"{o}/train.log", "rb") as b:
            a.write(b.read())
    nw = cfg["workers"]
    args = ["python", "tools/train_werni.py", "--data", dd, "--out", o, "--steps", str(cfg["steps"]),
            "--batch", str(cfg["batch"]), "--seed", str(cfg["seed"]), "--lr", str(cfg["lr"]),
            "--head-lr", str(cfg.get("head_lr", 1e-3)), "--draft-bias", "10", "--noisy-draft", "0.3", "--workers", str(nw),
            "--ema", "0.9998", "--eval-every", str(cfg["eval_every"]), "--save-every", str(cfg["save_every"]),
            "--resume", "--ctx-tokens", str(cfg["ctx_tokens"]), "--ctx-chars", str(cfg["ctx_chars"]),
            "--score-reg", "1e-4", "--max-reading", str(cfg["max_reading"])]
    if cfg.get("dev_size"):
        args += ["--dev-size", str(cfg["dev_size"])]
    if cfg.get("keep_at"):
        args += ["--keep-at", cfg["keep_at"]]
    if cfg.get("split_long", True):
        args.append("--split-long")
    if cfg.get("cajal"):
        args += ["--cajal", cfg["cajal"]]
    if init:
        args += ["--init", f"{V}/hf/{init}"]
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                         capture_output=True, text=True).stdout.strip()
    _log(o, f"区間 {seg_no} 開始 {run}; GPU {gpu}; {os.cpu_count()} cores; workers {nw}")
    import resource
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (1048576, 1048576))
    except Exception:
        pass
    t0 = time.time()
    with open(f"{o}/train.log", "w", encoding="utf-8") as lf:
        p = subprocess.Popen(args, cwd=code, stdout=lf, stderr=subprocess.STDOUT)

    st_path = f"{o}/train_state.pt"
    last_mtime = os.path.getmtime(st_path) if os.path.exists(st_path) else 0
    last_sync = time.time()
    wind_down = False
    terminated = False  # こちらで止めたか（学習が自分で終わったのとは区別する）

    def tail():
        try:
            lines = [l for l in open(f"{o}/train.log", encoding="utf-8", errors="replace") if l.strip()]
            return lines[-1].strip() if lines else ""
        except Exception:
            return ""

    n = 0
    while p.poll() is None:
        time.sleep(30)
        n += 1
        if n % 10 == 0:
            _log(o, f"[{run}] {tail()}")
        m = os.path.getmtime(st_path) if os.path.exists(st_path) else 0
        if m != last_mtime:
            last_mtime = m
            vol.commit()  # 5,000 歩ごとの保存を Volume に確定
            _log(o, f"train_state.pt を Volume に保存 ({tail()})")
            if wind_down and not _reached_end(o, cfg["steps"]):
                p.terminate()
                terminated = True
                break
            if token and time.time() - last_sync > cfg["sync_min"] * 60:
                _sync_hf(o, run, token, skip=cfg.get("hf_skip", ()))
                last_sync = time.time()
        if not wind_down and (time.time() - t0 > segment_h * 3600 or ctl.get(run, False)):
            wind_down = True
            _log(o, "区間の終わり（または STOP）: 次の train_state.pt の保存で止める")
    try:
        p.wait(timeout=300)
    except subprocess.TimeoutExpired:
        p.kill()
    code_rc = p.returncode
    finished = code_rc == 0 and not terminated
    with open(f"{o}/EXIT", "w") as f:
        f.write(f"exit {code_rc} {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}Z\n")
    if finished:
        shutil.copy(f"{o}/EXIT", f"{o}/DONE")
    vol.commit()
    if token and (finished or terminated):
        _sync_hf(o, run, token, state=terminated, skip=cfg.get("hf_skip", ()))  # 区間の切れ目では再開用に train_state も上げる
    _log(o, f"区間 {seg_no} 終了 rc={code_rc} finished={finished} {(time.time() - t0) / 3600:.2f} 時間")
    vol.commit()
    if finished:
        return "done"
    if terminated and not ctl.get(run, False):
        nxt = modal.Function.from_name(APP, "segment").spawn(cfg, seg_no + 1)
        _log(o, f"次の区間 {seg_no + 1} を spawn ({nxt.object_id})")
        vol.commit()
        return "continued"
    if terminated:
        return "stopped"
    raise RuntimeError(f"train_werni.py が rc={code_rc} で落ちた（retries でやり直す）: {tail()}")


@app.function(volumes={V: vol}, timeout=600)
def _status(run: str):
    vol.reload()
    o = f"{V}/runs/{run}"
    if not os.path.isdir(o):
        return f"runs/{run} がまだ無い"
    out = [f"runs/{run}: " + " ".join(sorted(os.listdir(o)))]
    for name in ["modal.log", "train.log"]:
        p = f"{o}/{name}"
        if os.path.exists(p):
            out.append(f"--- {name}")
            out += [l.rstrip() for l in open(p, encoding="utf-8", errors="replace").readlines()[-8:]]
    return "\n".join(out)


# ---------- 手元で動かす入口 ----------

def _shard_names(data, shards):
    a, _, b = shards.partition("-")
    return [f"{data}/train-{i:04d}.jsonl.gz" for i in range(int(a), int(b or a) + 1)] + [f"{data}/dev-0000.jsonl.gz"]


@app.local_entrypoint()
def seed(data: str = "dejerine-v3-alpha", shards: str = "0-19", init: str = "",
         code: str = "code/werni/werni-v3-code.tar.gz", resume_run: str = ""):
    """HF から手元に取り、Volume の hf/ に入れる（1 ファイルずつ、手元の空きを食わない）。"""
    from huggingface_hub import HfApi, hf_hub_download
    names = [code] + _shard_names(data, shards) + ([init] if init else [])
    if resume_run:
        names += [f for f in HfApi().list_repo_files(REPO, repo_type="dataset")
                  if f.startswith(f"runs/{resume_run}/")]
    have = set()
    try:
        for d in {os.path.dirname(n) for n in names}:
            have |= {e.path for e in vol.listdir(f"hf/{d}")}
    except Exception:
        pass
    tmp = os.path.join(os.environ.get("TMPDIR", "/tmp"), "werni-seed")
    for n in names:
        dst = f"runs/{resume_run}/{os.path.basename(n)}" if resume_run and n.startswith("runs/") else f"hf/{n}"
        if dst in have:
            print("あり", dst)
            continue
        p = hf_hub_download(REPO, n, repo_type="dataset", local_dir=tmp)
        with vol.batch_upload(force=True) as b:
            b.put_file(p, dst)
        os.remove(p)
        print("入れた", dst)


@app.local_entrypoint()
def start(run: str, steps: int = 1000000, batch: int = 64, lr: float = 5e-5, init: str = "",
          data: str = "dejerine-v3-alpha", workers: int = 0, seed: int = 1, ctx_tokens: int = 48,
          ctx_chars: int = 64, max_reading: int = 20, split_long: bool = True, eval_every: int = 5000,
          save_every: int = 5000, dev_size: int = 0, keep_at: str = "", sync_min: int = 120,
          code: str = "code/werni/werni-v3-code.tar.gz", reset: bool = False, segment_h: float = 23.0,
          cajal: str = "", head_lr: float = 1e-3, hf_skip: str = ""):
    """cajal は train_werni.py --cajal の値。hf_skip は HF に上げないファイル(カンマ区切り、例 model.pt,last.pt)。"""
    cfg = {"run": run, "steps": steps, "batch": batch, "lr": lr, "init": init, "data": data,
           "workers": workers or max(4, int(CPU) - 2), "seed": seed, "ctx_tokens": ctx_tokens,
           "ctx_chars": ctx_chars, "max_reading": max_reading, "split_long": split_long,
           "eval_every": eval_every, "save_every": save_every, "dev_size": dev_size, "keep_at": keep_at,
           "sync_min": sync_min, "code": code, "reset": reset, "gpu": ",".join(GPU),
           "segment_h": segment_h, "nonce": time.time(),
           "cajal": cajal, "head_lr": head_lr, "hf_skip": [x for x in hf_skip.split(",") if x]}
    ctl.pop(run, None)  # 前の stop の合図を消す
    fc = modal.Function.from_name(APP, "segment").spawn(cfg, 1)
    print(f"spawn した: {fc.object_id}  設定 {json.dumps(cfg, ensure_ascii=False)}")


@app.local_entrypoint()
def status(run: str):
    print(modal.Function.from_name(APP, "_status").remote(run))


@app.local_entrypoint()
def stop(run: str):
    ctl[run] = True
    print(f"{run} に止める合図を出した: 次の train_state.pt の保存で止まる（start し直すと合図は消える）")

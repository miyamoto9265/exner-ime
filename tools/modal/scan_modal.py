"""語ごとの外れ率の走査（tools/cajal/scan_errors.py）を Modal の GPU 1 台で回す。

GPU 1 台を複数プロセスで分け合う（ラティスを作る CPU 側が詰まるので、プロセス数 = CPU 数 - 1）。
置き場は Volume「exner-werni」の /vol/scan/<name>/: code/（スクリプト一式）、data/*.jsonl.gz、out/*.json。
重みは /vol/hf/runs/<run>/ema.pt（無ければ HF から取る）。

  modal volume put exner-werni <手元の一式> scan/<name>/...
  modal run --detach tools/modal/scan_modal.py::scan --name s1 --run v1-dj3-2000k
  modal volume get exner-werni scan/s1/out ./out
"""
import os
import subprocess
import time

import modal

V = "/vol"
REPO = "miyamoto9265/exner-broca-train"
image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("build-essential")
    .pip_install(
        "torch==2.12.0", "transformers==5.9.0", "tokenizers==0.22.2", "mecab-python3", "unidic-lite",
        "mozcpy==0.3.0", "numpy==2.3.4", "huggingface_hub[hf_xet]",
        extra_index_url="https://download.pytorch.org/whl/cu126",
    )
    .env({"HF_HOME": "/root/hf-cache", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
)
vol = modal.Volume.from_name("exner-werni")
app = modal.App("exner-scan", image=image)


@app.function(gpu="A10G", cpu=8, memory=32768, volumes={V: vol}, secrets=[modal.Secret.from_name("hf-exner")],
              timeout=8 * 3600)
def scan(name: str, run: str = "v1-dj3-2000k", weights: str = "ema.pt", procs: int = 6, split: int = 12, max_docs: int = 0, tick: int = 300):
    vol.reload()
    d = f"{V}/scan/{name}"
    m = f"{V}/hf/runs/{run}"
    need = [weights, "base.txt", "tokenizer.json", "tokenizer_config.json", "werni_config.json"]
    if not all(os.path.exists(f"{m}/{f}") for f in need):
        from huggingface_hub import snapshot_download
        snapshot_download(REPO, repo_type="dataset", local_dir=f"{V}/hf", token=os.environ.get("HF_TOKEN"),
                          allow_patterns=[f"runs/{run}/{f}" for f in need])
        vol.commit()
    os.makedirs(f"{d}/out", exist_ok=True)
    files = sorted(f for f in os.listdir(f"{d}/data") if f.endswith(".jsonl.gz"))
    jobs = [(f, k) for k in range(split) for f in files]  # (ファイル, 部分 k/split) を procs 本ずつ
    running, t0, last = [], time.time(), time.time()
    queue = list(jobs)
    tries = {}

    def start(f, k):
        out = f"{d}/out/{f[:-9]}-{k:02d}.json"
        log = open(f"/tmp/{f[:-9]}-{k:02d}.log", "w")
        cmd = ["python", f"{d}/code/tools/cajal/scan_errors.py", f"{m}/{weights}", f"{d}/data/{f}", out,
               "--part", f"{k}/{split}"] + (["--max-docs", str(max_docs)] if max_docs else [])
        return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT), log.name, (f, k)

    while queue or running:
        while queue and len(running) < procs:
            running.append(start(*queue.pop(0)))
        time.sleep(20)
        for p in list(running):
            if p[0].poll() is not None:
                running.remove(p)
                print("finished", p[1], p[0].returncode, open(p[1]).read()[-400:], flush=True)
                if p[0].returncode != 0 and tries.get(p[2], 0) < 3:  # 落ちたものは続きからやり直す
                    tries[p[2]] = tries.get(p[2], 0) + 1
                    queue.append(p[2])
        if time.time() - last > tick:
            last = time.time()
            vol.commit()
            tail = open(running[0][1]).read()[-200:] if running else ""
            smi = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu", "--format=csv,noheader"],
                                 capture_output=True, text=True).stdout.strip()
            print(f"{(time.time() - t0) / 60:.0f} min, gpu {smi}, running {len(running)}, queued {len(queue)} | {tail}", flush=True)
    vol.commit()
    return "done"

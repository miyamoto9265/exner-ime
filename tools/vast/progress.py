"""学習機の進み具合を小さな JSON にまとめる(werni_v2cj_onstart.sh が 10 分ごとに呼び、HF runs/<RUN>/progress.json に置く)。

train_werni.py のログ(再起動前の分 train-before-restart.log も)から、ステップ・損失・dev・速さの推移を拾い、
nvidia-smi・負荷・ディスク・メモリの今の値と、起動スクリプトのログの最後の行(準備中の様子)を足す。
推移は最大 MAX_POINTS 点に間引く。

  python progress.py RUN out_dir onstart.log progress.json
"""
import json, os, re, shutil, subprocess, sys, time

MAX_POINTS = 400
STEP = re.compile(r"^(\d+)/(\d+) 損失 ([0-9.]+).*? (\d+)s$")
DEV = re.compile(r"^\s+dev 文正解率 ([0-9.]+)%")
EMA = re.compile(r"^\s+EMA の dev 文正解率 ([0-9.]+)%")


def thin(xs, n=MAX_POINTS):
    if len(xs) <= n:
        return xs
    k = len(xs) / n
    return [xs[int(i * k)] for i in range(n - 1)] + [xs[-1]]


def parse(paths):
    loss, dev, speed, total, last_step = [], [], [], None, 0
    prev = None  # (step, secs) の直前の行(再起動で secs が戻ったら区切る)
    for p in paths:
        if not os.path.exists(p):
            continue
        prev = None
        for line in open(p, encoding="utf-8", errors="replace"):
            m = STEP.match(line)
            if m:
                s, total, l, sec = int(m[1]), int(m[2]), float(m[3]), int(m[4])
                loss.append([s, l])
                if prev and s > prev[0] and sec > prev[1]:
                    speed.append([s, round((s - prev[0]) / (sec - prev[1]), 3)])
                prev, last_step = (s, sec), s
                continue
            m = DEV.match(line)
            if m:
                dev.append([last_step, float(m[1])])
    return loss, dev, speed, total, last_step


def gpu():
    try:
        q = "utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,clocks.sm"
        v = subprocess.run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20).stdout.strip().split(", ")
        return dict(zip(("util", "mem_used", "mem_total", "temp", "power", "clock"), map(float, v)))
    except Exception:  # noqa: BLE001
        return None


def main():
    run, out, onstart_log, dst = sys.argv[1:5]
    loss, dev, speed, total, step = parse([os.path.join(out, "train-before-restart.log"), os.path.join(out, "train.log")])
    # 損失は 1,000 ステップごとの平均にする(100 ステップごとの行は多すぎる)
    agg, cur = [], []
    for s, l in loss:
        cur.append(l)
        if s % 1000 == 0:
            agg.append([s, round(sum(cur) / len(cur), 4)]); cur = []
    recent = [v for s, v in speed if s > step - 20000] or [v for _, v in speed[-5:]]
    sps = sum(recent) / len(recent) if recent else None
    tail = ""
    try:
        lines = [x.strip() for x in open(onstart_log, encoding="utf-8", errors="replace") if x.strip()]
        tail = next((x for x in reversed(lines) if x.startswith("[onstart]") or "Fetching" in x), lines[-1] if lines else "")
        tail = tail.split("\r")[-1][-200:]
    except OSError:
        pass
    train_tail = ""
    try:  # 学習ログの最後の数行(始まらないときの原因を見るため)
        tl = [x.rstrip() for x in open(os.path.join(out, "train.log"), encoding="utf-8", errors="replace") if x.strip()]
        train_tail = "\n".join(x.split("\r")[-1][-300:] for x in tl[-5:])
    except OSError:
        pass
    du = shutil.disk_usage(out)
    mem = {}
    try:
        for x in open("/proc/meminfo"):
            k, v = x.split(":")[0], x.split()[1]
            if k in ("MemTotal", "MemAvailable"):
                mem[k] = round(int(v) / 2**20, 1)
    except OSError:
        pass
    state = "done" if os.path.exists(os.path.join(out, "DONE")) else \
        "failed" if os.path.exists(os.path.join(out, "EXIT")) and "exit 0" not in open(os.path.join(out, "EXIT")).read() else \
        "training" if loss else "preparing"
    saved = sorted(f for f in os.listdir(out) if re.match(r"step\d+-(ema|last|train_state)\.pt$", f)) if os.path.isdir(out) else []
    p = {"run": run, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "state": state,
         "step": step, "total": total, "steps_per_sec": round(sps, 3) if sps else None,
         "eta_hours": round((total - step) / sps / 3600, 1) if sps and total else None,
         "loss": thin(agg), "dev": thin(dev), "speed": thin(speed[::10] + speed[-1:]),
         "last_loss": loss[-1][1] if loss else None, "last_dev": dev[-1][1] if dev else None,
         "gpu": gpu(), "load": [round(x, 1) for x in os.getloadavg()], "cpus": os.cpu_count(),
         "disk_free_gb": round(du.free / 2**30, 1), "mem_gb": mem, "onstart_tail": tail, "train_tail": train_tail, "kept": saved}
    json.dump(p, open(dst + ".tmp", "w"), ensure_ascii=False)
    os.replace(dst + ".tmp", dst)


if __name__ == "__main__":
    main()

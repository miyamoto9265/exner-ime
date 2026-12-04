"""足りない組の文を、ファイルを 1 つずつ掘り進めて集める(mine_select.py を繰り返し呼ぶ)。

読みごとに「まだ要る文の数」(MeCab の読みで数えた文、足りない量 × --need-factor)を持ち、ファイルを 1 つ掘るたびに
見つかった分を引く。0 になった読みは次のファイルから探さないので、珍しい読みだけが残るにつれて抜き出す量が減る。
先に手元のファイル(Dejerine の使わなかった文書)、次に HF のファイル(生の FineWeb-2)を順に掘る。HF のファイルは
1 つ先を裏で落とし、掘ったら消す。全部の読みが 0 になるか、ファイルが尽きたら止まる。

  python tools/cajal/mine_driver.py plan.json counts.json out_dir --local pool-rest-*.parquet
      --hf-repo HuggingFaceFW/fineweb-2 --hf-dir data/jpn_Jpan/train --ban eval-13grams.txt.gz [--need-factor 1.5]
"""
import argparse, glob, json, os, shutil, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan"); ap.add_argument("counts"); ap.add_argument("out")
    ap.add_argument("--local", nargs="*", default=[])
    ap.add_argument("--hf-repo", default=""); ap.add_argument("--hf-dir", default="")
    ap.add_argument("--hf-max", type=int, default=0, help="HF のファイルを掘る数の上限(0 で全部)")
    ap.add_argument("--ban", default="")
    ap.add_argument("--need-factor", type=float, default=1.5)
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    short = {r: v for r, v in json.load(open(a.plan, encoding="utf-8"))["short"].items() if v >= 1}
    state_path = os.path.join(a.out, "need.json")
    if os.path.exists(state_path):  # 続きから
        st = json.load(open(state_path, encoding="utf-8"))
    else:
        st = {"need": {r: a.need_factor * v for r, v in short.items()}, "done": [], "found": {}}
    jobs = [("local", f) for f in a.local]
    if a.hf_repo:
        from huggingface_hub import HfApi, hf_hub_download
        hf = sorted(f.path for f in HfApi().list_repo_tree(a.hf_repo, a.hf_dir, repo_type="dataset") if f.path.endswith(".parquet"))
        jobs += [("hf", f) for f in hf[:a.hf_max or None]]
    try:
        quota = open("/sys/fs/cgroup/cpu.max").read().strip()
    except OSError:
        quota = "?"
    print(f"[driver] cpus {os.cpu_count()} affinity {len(os.sched_getaffinity(0))} cgroup cpu.max {quota}; "
          f"{len(jobs)} files, {len(st['done'])} done", flush=True)
    dl_dir = os.path.join(a.out, "dl")
    fetched = {}

    def fetch(name):
        for t in range(5):
            try:
                fetched[name] = hf_hub_download(a.hf_repo, name, repo_type="dataset", local_dir=dl_dir)
                return
            except Exception as e:  # noqa: BLE001
                print("download failed", name, e, file=sys.stderr, flush=True); time.sleep(30 * (t + 1))
        fetched[name] = None

    th = None
    for k, (kind, name) in enumerate(jobs):
        left = sum(1 for v in st["need"].values() if v > 0)
        if not left:
            break
        if name in st["done"]:
            continue
        path = name
        if kind == "hf":
            if th is not None:
                th.join()
            if name not in fetched:
                fetch(name)
            path = fetched.pop(name, None)
            nxt = next((n for kd, n in jobs[k + 1:] if kd == "hf" and n not in st["done"]), None)
            th = threading.Thread(target=fetch, args=(nxt,)) if nxt else None
            if th:
                th.start()
            if not path:
                continue
        need_path = os.path.join(a.out, "need-now.json")
        json.dump(st["need"], open(need_path, "w", encoding="utf-8"), ensure_ascii=False)
        sub = os.path.join(a.out, f"sel-{k:04d}")
        shutil.rmtree(sub, ignore_errors=True)  # 途中で止まった前回の出力を残さない
        cmd = [sys.executable, os.path.join(HERE, "mine_select.py"), a.plan, a.counts, sub, path, "--need", need_path,
               "--workers", str(a.workers)]
        if kind == "hf":
            cmd += ["--source-name", "fineweb2hf", "--license", "ODC-BY-1.0"]
        if a.ban:
            cmd += ["--ban", a.ban]
        t0 = time.time()
        r = subprocess.run(cmd)  # mine_select の途中経過(標準エラー)はそのままログへ
        if r.returncode:
            sys.exit(f"mine_select failed on {name}")
        m = json.load(open(os.path.join(sub, "MINE.json"), encoding="utf-8"))
        for rd, n in m["hit"].items():
            st["need"][rd] = st["need"].get(rd, 0) - n
            st["found"][rd] = st["found"].get(rd, 0) + n
        st["done"].append(name)
        json.dump(st, open(state_path, "w", encoding="utf-8"), ensure_ascii=False)
        if kind == "hf":
            os.remove(path)
        left = sum(1 for v in st["need"].values() if v > 0)
        print(f"[driver] {k + 1}/{len(jobs)} {name} {time.time() - t0:.0f}s windows {m['total'].get('mini_docs', 0)} "
              f"hits {m['total'].get('hit_sents', 0)} readings still needed {left}", flush=True)
    if th:
        th.join()
    print("[driver] done", len(st["done"]), "files; readings still needed",
          sum(1 for v in st["need"].values() if v > 0), flush=True)


if __name__ == "__main__":
    main()

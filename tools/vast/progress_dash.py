"""進み具合のページ(Dashboard)に載せる 2 つの JSON を作る。

HF runs/<RUN>/progress.json(学習マシンが 10 分ごとに置く、tools/vast/progress.py)と vast のマシンの情報(料金・場所・
これまでの費用)から、
  status.json  … 今の様子 1 行(ステップ、速さ、終わりの見込み、GPU、負荷、ディスク、更新時刻)
  history.json … ステップごとの損失・dev・速さの推移
を {rows, meta} の形で out_dir に書く。

  python tools/vast/progress_dash.py run-33 out_dir [--label run-33]
"""
import argparse, datetime, json, os, urllib.request

REPO = "miyamoto9265/exner-broca-train"
JST = datetime.timezone(datetime.timedelta(hours=9))
STATE = {"training": "学習中", "preparing": "準備中", "done": "完了", "failed": "止まった"}


PRIOR_USD = {"run-33": 6.36}  # 自動の借り手より前に手で借りたマシンの実費(台帳、1〜3 台目と二重借り)


def total_cost(run, current, instance_id=None):
    """この学習の費用の合計: 手で借りた分 + 自動の借り手が借りたほかのマシンの分 + 今のマシン。
    状態ファイルの instances には今のマシンも入っているので、そこからは今のマシンを除いて足す(二重に数えない)。"""
    try:
        insts = json.load(open(f"/mnt/project-files/vast-autopilot/{run}.json")).get("instances", {})
    except Exception:  # noqa: BLE001
        return None
    spent = sum(e.get("cost", 0) for k, e in insts.items() if k != str(instance_id))
    return round(PRIOR_USD.get(run, 0.0) + spent + (current or 0.0), 2)


def vast(label):
    """label の付いた今のマシン(交代しても同じ label で借りる)。"""
    try:
        req = urllib.request.Request("https://console.vast.ai/api/v1/instances/", headers={"Authorization": "Bearer x"})  # v0 は 2026-12-07 に廃止(410)
        ds = [d for d in json.load(urllib.request.urlopen(req, timeout=30))["instances"] if d.get("label") == label]
        if not ds:
            return {"machine": "借りているマシンなし", "machine_status": "なし"}
        d = max(ds, key=lambda d: d["start_date"]); instance = d["id"]
        hours = (datetime.datetime.now().timestamp() - d["start_date"]) / 3600
        return {"machine": f"vast {instance}（{d.get('geolocation') or '?'}、{d.get('gpu_name')}、{d.get('cpu_name') or ''}）",
                "price_per_hour": round(d["dph_total"], 3), "hours_rented": round(hours, 1),
                "machine_cost": round(hours * d["dph_total"], 2), "machine_status": d.get("actual_status"),
                "instance_id": instance}
    except Exception as e:  # noqa: BLE001
        return {"machine": "?", "machine_status": f"取得できず: {type(e).__name__}"}


def jst(iso):
    t = datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    return t.astimezone(JST)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run"); ap.add_argument("out"); ap.add_argument("--label", default="", help="vast のマシンの label(既定は run 名)")
    a = ap.parse_args()
    from huggingface_hub import hf_hub_download
    try:
        p = json.load(open(hf_hub_download(REPO, f"runs/{a.run}/progress.json", repo_type="dataset", force_download=True)))
    except Exception:  # noqa: BLE001
        p = {"state": "preparing", "time": None, "step": 0, "total": None}
    now = datetime.datetime.now(JST)
    g = p.get("gpu") or {}
    row = {"run": a.run, "state": STATE.get(p.get("state"), p.get("state")),
           "step": p.get("step") or 0, "total": p.get("total"),
           "pct": round(100 * p["step"] / p["total"], 2) if p.get("total") else None,
           "steps_per_sec": p.get("steps_per_sec"), "eta_hours": p.get("eta_hours"),
           "eta_jst": (now + datetime.timedelta(hours=p["eta_hours"])).strftime("%m/%d %H:%M") if p.get("eta_hours") else None,
           "last_loss": p.get("last_loss"), "last_dev": p.get("last_dev"),
           "gpu_util": g.get("util"), "gpu_temp": g.get("temp"), "gpu_power": g.get("power"),
           "gpu_mem_gb": round(g["mem_used"] / 1024, 1) if g.get("mem_used") is not None else None,
           "load1": (p.get("load") or [None])[0], "cpus": p.get("cpus"), "disk_free_gb": p.get("disk_free_gb"),
           "mem_avail_gb": (p.get("mem_gb") or {}).get("MemAvailable"),
           "reported_jst": jst(p["time"]).strftime("%m/%d %H:%M") if p.get("time") else None,
           "report_age_min": round((now - jst(p["time"])).total_seconds() / 60) if p.get("time") else None,
           "copied_jst": now.strftime("%m/%d %H:%M"), "onstart_tail": p.get("onstart_tail") or "",
           "kept": "、".join(p.get("kept") or []) or "まだなし"}
    row.update(vast(a.label or a.run))
    # 「これまでの費用」は学習全体の合計(マシンを替えても 0 に戻らない)。今のマシンだけの分は machine_cost
    row["cost_so_far"] = total_cost(a.run, row.get("machine_cost"), row.pop("instance_id", None))
    try:  # 最後に HF へ同期できた時刻(train_state.pt の更新)。満杯などで同期が止まっても学習マシンの報告には出ないため
        from huggingface_hub import HfApi
        i = HfApi().get_paths_info(REPO, [f"runs/{a.run}/train_state.pt"], repo_type="dataset", expand=True)
        t = i[0].last_commit.date if i and i[0].last_commit else None
        row["synced_jst"] = t.astimezone(JST).strftime("%m/%d %H:%M") if t else "まだなし"
        row["sync_age_min"] = round((now - t).total_seconds() / 60) if t else None
    except Exception as e:  # noqa: BLE001
        row["synced_jst"] = f"取得できず: {type(e).__name__}"
    by = {}
    for key in ("loss", "dev", "speed"):
        for s, v in p.get(key) or []:
            by.setdefault(s, {"step": s, "loss": None, "dev": None, "speed": None})[key] = v
    hist = [by[s] for s in sorted(by)]
    meta = [{"label": "作り方", "value": "学習マシンが 10 分ごとに HF runs/%s/progress.json を置き、"
             "Claude が 1 時間ごとに tools/vast/progress_dash.py でこの形に直して写す" % a.run}]
    os.makedirs(a.out, exist_ok=True)
    json.dump({"rows": [row], "meta": meta}, open(os.path.join(a.out, "status.json"), "w"), ensure_ascii=False)
    json.dump({"rows": hist, "meta": meta}, open(os.path.join(a.out, "history.json"), "w"), ensure_ascii=False)
    print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""vast.ai の自動の借り手(長い学習を安い機でつなぐ)。20 分ごとに 1 回呼ぶ(このスレッドの定期作業から)。

1 回の呼び出しでやること:
  1. HF runs/<RUN>/DONE があれば label の機を全部破棄して終わり。
  2. label の機が 2 台以上なら新しいほうを破棄(二重借りの防止)。
  3. 1 台あれば点検する。だめなら破棄し、機の番号を「二度と借りない」に入れる(中断ありで止められただけなら入れない)。
       - 借りてから START_MIN 分たっても学習が始まらない(HF progress.json がこの機の起動後に state=training にならない)
       - 学習中に、直近の速さが MIN_SPS 未満 / GPU 使用率が MIN_GPU 未満 / 報告が STALE_MIN 分以上途切れる が 2 回続く
       - 中断ありで止められて(実際の状態が running でない)OUTBID_MIN 分たつ
  4. 0 台なら条件に合う一番安い機を借りる(中断ありの入札を先に、無ければ中断なし)。HF の再開用ファイルから続く。
     使った額の合計が BUDGET を超えていたら借りない。

状態(二度と借りない機・点検の回数・使った額)は STATE(JSON)に残す。--dry-run で何もせず判断だけ表示。

  python tools/vast/autopilot.py --run run-33 --state /mnt/project-files/vast-autopilot/run-33.json [--dry-run]

点検用の枝(本線とは別の機で並行): --run は HF の置き場とラベル、--env で onstart に渡す値を足す。
config の wait_for(HF のパス)があれば、それが HF に現れるまで借りない。
  python tools/vast/autopilot.py --run run-33-d500k --env RUN=run-33 --env BRANCH_FROM=500000 \
      --state /mnt/project-files/vast-autopilot/run-33-d500k.json
"""
import argparse, datetime, json, os, time, urllib.error, urllib.parse, urllib.request

API = "https://console.vast.ai/api/v0"
API_V1 = "https://console.vast.ai/api/v1"
REPO = "miyamoto9265/exner-broca-train"
IMAGE = "pytorch/pytorch:2.5.1-cuda12.4-cudnn9-devel"
BOOT = """#!/bin/bash
pip install -q -U "huggingface_hub[hf_xet]>=1.5,<2.0"
mkdir -p /workspace && cd /workspace
until hf download {repo} code/werni/werni_v2cj_onstart.sh --repo-type dataset --local-dir /workspace/boot -q; do sleep 30; done
bash /workspace/boot/code/werni/werni_v2cj_onstart.sh
"""
DEFAULTS = dict(mode="both", max_bid=0.30, max_ondemand=0.40, min_cores=32, min_rel=0.98, min_dlperf=95,
                min_inet=300, min_pcie=10, bad_cpu=["E7-", "E5-", " v2", " v3"], disk=150, budget=80.0, start_min=50, min_sps=5.0, min_gpu=50, stale_min=40,
                outbid_min=20, sync_min=30, exclude_cc=["CN"])


def call(method, path, body=None, api=API):
    req = urllib.request.Request(api + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer x", "Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req, timeout=60))
    except urllib.error.HTTPError as e:
        # vast は v0 の一部を廃止して 410 を返す(2026-12-07、GET /instances/)。そのときは v1 で同じ呼び出しをする
        if e.code == 410 and api == API:
            return call(method, path, body, API_V1)
        raise


def list_instances():
    """借りているインスタンスの一覧(v1、ページ分け)。"""
    out, tok = [], None
    while True:
        r = call("GET", "/instances/" + (f"?next_token={urllib.parse.quote(tok)}" if tok else ""), api=API_V1)
        out += r.get("instances") or []
        tok = r.get("next_token")
        if not tok:
            return out


def log(st, msg):
    line = f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M}Z {msg}"
    print(line)
    st.setdefault("log", []).append(line)
    st["log"] = st["log"][-200:]


def hf_json(path):
    from huggingface_hub import hf_hub_download
    try:
        return json.load(open(hf_hub_download(REPO, path, repo_type="dataset", force_download=True)))
    except Exception:  # noqa: BLE001
        return None


def hf_exists(path):
    from huggingface_hub import HfApi
    try:
        return HfApi().file_exists(REPO, path, repo_type="dataset")
    except Exception:  # noqa: BLE001
        return False


def offers(c, kind, bad):
    q = {"gpu_name": {"eq": "RTX 4090"}, "num_gpus": {"eq": 1}, "rentable": {"eq": True}, "verified": {"eq": True},
         "cpu_cores_effective": {"gte": c["min_cores"]}, "reliability2": {"gte": c["min_rel"]},
         "dlperf": {"gte": c["min_dlperf"]}, "inet_down": {"gte": c["min_inet"]}, "disk_space": {"gte": c["disk"]},
         "type": kind, "order": [["min_bid" if kind == "bid" else "dph_total", "asc"]], "limit": 60}
    out = []
    for o in call("POST", "/bundles/", q)["offers"]:
        cc = (o.get("geolocation") or "").split(",")[-1].strip()
        if o.get("machine_id") in bad or cc in c["exclude_cc"]:
            continue
        # 学習はデータ作りに CPU を使う: 古い Xeon(E5/E7、v2/v3)は 1 コアが遅く、4090 でも半分の速さだった(run-33、E7-4880 v2)
        if (o.get("pcie_bw") or 0) < c["min_pcie"] or any(b in (o.get("cpu_name") or "") for b in c["bad_cpu"]):
            continue
        price = o.get("min_bid") if kind == "bid" else o["dph_total"]
        if price is None or price > (c["max_bid"] if kind == "bid" else c["max_ondemand"]):
            continue
        out.append((price, o))
    return sorted(out, key=lambda x: (round(x[0], 2), -(x[1].get("cpu_ghz") or 0)))


def rent(c, st, run, label, dry, extra_env=None):
    kinds = {"bid": ["bid"], "ondemand": ["on-demand"], "both": ["bid", "on-demand"],
             "ondemand_first": ["on-demand", "bid"]}[c["mode"]]
    for kind in kinds:
        cand = offers(c, kind, set(st["bad_machines"]))
        # 一覧の先頭が借りられないことがある(400、2026-12-09)。そのときは次の候補を試す
        for price, o in cand[:5]:
            if _rent_one(c, st, run, label, dry, extra_env, kind, price, o):
                return
    log(st, "no offer matches")


def _rent_one(c, st, run, label, dry, extra_env, kind, price, o):
    if True:
        body = {"client_id": "me", "image": IMAGE, "disk": c["disk"], "label": label, "runtype": "ssh_direct",
                "onstart": BOOT.format(repo=REPO), "env": {"RUN": run, "SYNC_MIN": str(c["sync_min"]), **(extra_env or {})}}
        if kind == "bid":
            # 安い入札は 1 日に何度も負けて止まる(12/5 に 6 回以上)。上限いっぱいで入れて止められにくくする
            body["price"] = round(c["max_bid"] if c.get("bid_at_max", True) else min(c["max_bid"], max(price * 1.2, price + 0.03)), 3)
        desc = (f"{kind} offer {o['id']} machine {o.get('machine_id')} {o.get('geolocation')} "
                f"{o['cpu_cores_effective']:.0f} cores dlperf {o.get('dlperf', 0):.0f} "
                f"price {body.get('price', price):.3f}/h (+storage)")
        if dry:
            log(st, "would rent " + desc)
            return True
        try:
            r = call("PUT", f"/asks/{o['id']}/", body)
        except urllib.error.HTTPError as e:
            log(st, f"rent failed {e.code} {e.read()[:200]!r} " + desc)
            return False
        log(st, f"rented {r.get('new_contract')} " + desc)
        st["instances"][str(r.get("new_contract"))] = {"machine": o.get("machine_id"), "kind": kind, "strikes": 0,
                                                       "rented": time.time()}
        return True


def destroy(st, d, why, blacklist, dry):
    log(st, f"{'would destroy' if dry else 'destroy'} {d['id']} (machine {d.get('machine_id')}): {why}")
    if dry:
        return
    call("DELETE", f"/instances/{d['id']}/")
    if blacklist and d.get("machine_id") not in st["bad_machines"]:
        st["bad_machines"].append(d.get("machine_id"))


def spent(st, ds):
    """借りた機ごとの費用(今いる機は経過時間 x 時間単価、消えた機は最後に見た値)を足す。"""
    for d in ds:
        e = st["instances"].setdefault(str(d["id"]), {"machine": d.get("machine_id"), "strikes": 0,
                                                       "rented": d["start_date"]})
        e["cost"] = round((time.time() - d["start_date"]) / 3600 * (d.get("dph_total") or 0), 3)
    return sum(e.get("cost", 0) for e in st["instances"].values())


def check(c, st, d, prog):
    """だめなら理由、よければ None。2 回続いたら破棄する種類は strikes で数える。"""
    e = st["instances"][str(d["id"])]
    age_min = (time.time() - d["start_date"]) / 60
    if d.get("actual_status") != "running":
        e.setdefault("down_since", time.time())
        if (time.time() - e["down_since"]) / 60 >= c["outbid_min"]:
            return f"not running for {c['outbid_min']} min (status {d.get('actual_status')})", False
        return None, False
    e.pop("down_since", None)
    t = prog and prog.get("time") and datetime.datetime.strptime(prog["time"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc).timestamp()
    fresh = bool(t and t > d["start_date"])
    if not fresh or prog.get("state") != "training":
        if age_min >= c["start_min"]:
            return f"training not started after {age_min:.0f} min", True
        return None, False
    bad = []
    sp = [v for s, v in (prog.get("speed") or [])[-3:]]
    if sp and sum(sp) / len(sp) < c["min_sps"]:
        bad.append(f"speed {sum(sp) / len(sp):.2f}/s")
        if len(sp) == 3 and max(sp) < 0.7 * c["min_sps"]:  # はっきり遅い機は 1 回で見切る
            e["strikes"] = 1
    # GPU 使用率はその瞬間の値(評価・保存の間は 0%)なので、速さも落ちているときだけ数える
    if sp and sp[-1] < c["min_sps"] and (prog.get("gpu") or {}).get("util", 100) < c["min_gpu"]:
        bad.append(f"GPU {(prog.get('gpu') or {}).get('util')}%")
    if (time.time() - t) / 60 >= c["stale_min"]:
        bad.append(f"report {(time.time() - t) / 60:.0f} min old")
    if bad:
        e["strikes"] = e.get("strikes", 0) + 1
        return (", ".join(bad), True) if e["strikes"] >= 2 else (None, False)
    e["strikes"] = 0
    return None, False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True); ap.add_argument("--label", default="")
    ap.add_argument("--state", required=True); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--env", action="append", default=[], help="KEY=VALUE を onstart の環境に足す(繰り返し可)")
    a = ap.parse_args()
    extra_env = dict(kv.split("=", 1) for kv in a.env)
    label = a.label or a.run
    st = json.load(open(a.state)) if os.path.exists(a.state) else {}
    st.setdefault("config", {}); st.setdefault("bad_machines", []); st.setdefault("instances", {})
    c = {**DEFAULTS, **st["config"]}
    if not c.get("enabled", True):
        print("autopilot disabled"); return
    ds = sorted((d for d in list_instances() if d.get("label") == label),
                key=lambda d: d["start_date"])
    total = spent(st, ds)
    if hf_exists(f"runs/{a.run}/DONE"):
        for d in ds:
            destroy(st, d, "run finished", False, a.dry_run)
        log(st, "DONE"); st["config"]["enabled"] = False
    else:
        for d in ds[1:]:
            destroy(st, d, "second machine with the same label", False, a.dry_run)
        ds = ds[:1]
        if ds:
            why, bl = check(c, st, ds[0], hf_json(f"runs/{a.run}/progress.json"))
            if why:
                destroy(st, ds[0], why, bl, a.dry_run); ds = []
            else:
                log(st, f"ok {ds[0]['id']} {ds[0].get('actual_status')}")
        if not ds:
            if c.get("wait_for") and not hf_exists(c["wait_for"]):
                log(st, f"waiting for {c['wait_for']}")
            elif total >= c["budget"]:
                log(st, f"budget reached ({total:.2f} >= {c['budget']} USD), not renting")
            else:
                rent(c, st, a.run, label, a.dry_run, extra_env)
    st["spent_usd"] = round(total, 2)
    if not a.dry_run:
        os.makedirs(os.path.dirname(a.state) or ".", exist_ok=True)
        json.dump(st, open(a.state + ".tmp", "w"), ensure_ascii=False, indent=1)
        os.replace(a.state + ".tmp", a.state)


if __name__ == "__main__":
    main()

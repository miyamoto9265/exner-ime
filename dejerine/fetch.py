"""LLM-jp Corpus v4 から、レシピの出典のファイルを data/src/llm-jp-corpus-v4/ に取ってくる。

どのファイルを取るかは、レシピの seed と出典名から決まる(同じレシピなら同じファイル)。
取得元はブランチではなくコミットに固定し、コミット・バイト数・SHA-256・取得日時を FETCH.json に残す。
既にあるファイルは SHA-256 を確かめるだけで取り直さない。途中で切れたら続きから取る。
LLM-jp のサーバーは同時接続数を絞っているので、1 ファイルずつ順に取る。

使い方: python -m dejerine.fetch [--data data] [--recipe dejerine/recipe.toml] [--dry-run]
"""
import argparse
import datetime
import hashlib
import json
import os
import random
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request


PAUSE = 5  # ファイルの間に置く秒数(サーバーの制限に当たりにくくする)


def api_json(url):
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.load(r)
        except OSError as e:
            if attempt == 4:
                raise
            print("  再試行:", e, file=sys.stderr)
            time.sleep(2 ** attempt)


def tree(api, ref, path):
    out, page = [], 1
    while True:
        q = urllib.parse.urlencode({"path": path, "recursive": "true", "per_page": 100, "page": page, "ref": ref})
        items = api_json(f"{api}/repository/tree?{q}")
        out += [x["path"] for x in items if x["type"] == "blob" and x["path"].endswith(".jsonl.gz")]
        if len(items) < 100:
            return sorted(out)
        page += 1


def select(recipe, api, commit):
    """出典ごとの、取るファイルの一覧(リポジトリ内のパス)。"""
    chosen = {}
    for src in recipe["source"]:
        if src["kind"] != "llmjp":
            continue
        files = []
        for p in src["paths"]:
            all_files = tree(api, commit, p["path"])
            n = p.get("sample_files")
            if n and n < len(all_files):
                rng = random.Random(f"{recipe['seed']}:{src['name']}:{p['path']}")
                pick = sorted(rng.sample(all_files, n))
            else:
                pick = all_files
            print(f"{src['name']}: {p['path']} から {len(pick)}/{len(all_files)} ファイル")
            files += pick
        chosen[src["name"]] = files
    return chosen


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def download(url, dest, attempts=20):
    """続きから取れるように .part に書き、終わったら名前を変える。

    サーバーは取りすぎると 429(Too Many Requests)を返すので、そのときは Retry-After か、
    なければ長めに(最大 15 分)待ってから続ける。"""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    for attempt in range(attempts):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        wait = min(60, 2 ** attempt)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                if have and r.status != 206:
                    have = 0  # 続きを受け付けなかったので最初から
                total = have + int(r.headers.get("Content-Length", 0))
                with open(part, "ab" if have else "wb") as f:
                    while True:
                        block = r.read(1 << 22)
                        if not block:
                            break
                        f.write(block)
            if os.path.getsize(part) == total:
                os.replace(part, dest)
                return
            print(f"  途中で切れた({os.path.getsize(part)}/{total})。続きから", file=sys.stderr)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                after = e.headers.get("Retry-After")
                wait = int(after) if after and after.isdigit() else min(900, 60 * (attempt + 1))
                print(f"  429: {wait} 秒待つ", file=sys.stderr, flush=True)
            else:
                print("  再試行:", e, file=sys.stderr)
        except OSError as e:
            print("  再試行:", e, file=sys.stderr)
        time.sleep(wait)
    raise RuntimeError("取れなかった: " + url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--recipe", default=os.path.join(os.path.dirname(__file__), "recipe.toml"))
    ap.add_argument("--dry-run", action="store_true", help="取るファイルの一覧を出すだけ")
    args = ap.parse_args()
    recipe = tomllib.load(open(args.recipe, "rb"))
    cfg = recipe["llmjp"]
    root = os.path.join(args.data, cfg["local"])
    state_path = os.path.join(root, "FETCH.json")
    state = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) else {"files": {}}

    commit = state.get("commit")
    if not commit:
        commit = api_json(f"{cfg['api']}/repository/branches/main")["commit"]["id"]
    print("コミット:", commit)
    chosen = select(recipe, cfg["api"], commit)
    if args.dry_run:
        return
    state.update({"repo": cfg["repo"], "commit": commit})
    state.setdefault("selected", {})
    state["selected"][f"{recipe['name']}-{recipe['version']}"] = chosen
    os.makedirs(root, exist_ok=True)

    todo = sorted({f for files in chosen.values() for f in files})
    for i, rel in enumerate(todo, 1):
        dest = os.path.join(root, rel)
        known = state["files"].get(rel)
        if known and os.path.exists(dest):
            if os.path.getsize(dest) == known["bytes"]:
                continue
        url = f"{cfg['repo']}/-/raw/{commit}/{rel}"
        t0 = time.time()
        if not os.path.exists(dest):
            download(url, dest)
        state["files"][rel] = {
            "bytes": os.path.getsize(dest),
            "sha256": sha256(dest),
            "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(state_path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        os.replace(state_path + ".tmp", state_path)
        mb = state["files"][rel]["bytes"] / 1e6
        print(f"[{i}/{len(todo)}] {rel} {mb:.0f}MB {mb / max(1e-9, time.time() - t0):.1f}MB/s", flush=True)
        time.sleep(PAUSE)
    with open(state_path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(state_path + ".tmp", state_path)
    print("完了:", len(todo), "ファイル")
    fetch_urls(recipe, args.data)


def fetch_urls(recipe, data):
    """LLM-jp 以外で、レシピに url を書いた出典(会話コーパスの zip など)を local_files に取る。
    取ったものは data/src/URLS.json に URL・バイト数・SHA-256・取得日時を残す。"""
    state_path = os.path.join(data, "src", "URLS.json")
    state = json.load(open(state_path, encoding="utf-8")) if os.path.exists(state_path) else {}
    for src in recipe["source"]:
        for url, rel in zip(src.get("urls", []), src.get("local_files", [])):
            dest = os.path.join(data, rel)
            if not os.path.exists(dest):
                print(f"{src['name']}: {url}", flush=True)
                download(url, dest)
            state[rel] = {"url": url, "bytes": os.path.getsize(dest), "sha256": sha256(dest),
                          "fetched_at": state.get(rel, {}).get("fetched_at") or
                          datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()

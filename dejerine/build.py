"""Dejerine を作る。段階ごとに作業フォルダへ書き出すので、途中で止まっても終わった段階からやり直せる。

段階:
  clean   出典を読み、出典に固有の掃除と正規化をして work/s1 に書く。Web 系は行のハッシュも残す
  boiler  Web 系の出典全体で、boiler_min_docs 以上の文書に出てくる行を定型文として集める
  evalfreq 評価データの文脈にだけ出る n 文字の並びが、コーパスの何文書に出るかを数える(v3。決まり文句を除外に使わない)
  refine  定型文の行を消し、質の検査をし、評価データと重なる文を消し、MinHash を計算して work/s2 に書く
  dedup   全出典をまたいで、ほぼ同じ文書のまとまりを見つけ、priority の高い出典の 1 つだけを残す
  casual  kind = "casual" の出典(v3 の web_casual)のために、親の出典の文書の話し言葉らしさを数える
  pool    残った文書を出典ごとに pool/ に書く。文書 id のハッシュで dev・test を分ける
  decontam あとからレシピに足した評価データと重なる文を pool・dev・test から消す(足していなければ何もしない)
  mix     レシピの比率で混ぜ、全体をシャッフルして train/ のシャードに分ける
  card    manifest.json と README.md(データセットの説明)を書く

使い方: python -m dejerine.build [all|clean|boiler|evalfreq|refine|dedup|casual|pool|decontam|mix|card ...] [--data data] [--workers 8]
出力: data/dejerine/v<version>/
"""
import argparse
import collections
import glob
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
import tomllib
from multiprocessing import Pool

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from . import casual, sources, text as T

STAGES = ["clean", "boiler", "evalfreq", "refine", "dedup", "casual", "pool", "decontam", "mix", "card"]
WEB_BATCH = 20_000
REFINE_CHUNK = 100_000_000  # refine は s1 を約 100MB ずつに分けて並列に回す(大きい 1 ファイルが全体を待たせない)
DUP_LINE_MIN = 10  # 同じ行の割合は 10 字以上の行で数える(「第一条」「附　則」のような短い行の繰り返しは普通)
S1 = pa.schema([("id", pa.string()), ("text", pa.string()), ("url", pa.string()), ("date", pa.string()),
                ("meta", pa.string())])
DOC = pa.schema([("id", pa.string()), ("text", pa.string()), ("source", pa.string()), ("license", pa.string()),
                 ("url", pa.string()), ("date", pa.string()), ("meta", pa.string()), ("chars", pa.int32())])
TRAIN = DOC.append(pa.field("epoch", pa.int16()))


class Ctx:
    def __init__(self, args):
        self.data = args.data
        self.recipe_path = args.recipe
        self.recipe = tomllib.load(open(args.recipe, "rb"))
        self.out = os.path.join(args.data, "dejerine", "v" + self.recipe["version"])
        self.work = os.path.join(self.out, "work")
        self.workers = args.workers
        self.sources = {s["name"]: s for s in self.recipe["source"]}
        total = sum(s["ratio"] for s in self.recipe["source"])
        if abs(total - 1) > 1e-6:
            sys.exit(f"ratio の合計が 1 ではない: {total}")

    def path(self, *p):
        return os.path.join(self.out, *p)

    def stats_path(self, stage):
        return os.path.join(self.work, f"{stage}.json")

    def save_stats(self, stage, stats):
        os.makedirs(self.work, exist_ok=True)
        with open(self.stats_path(stage), "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=1)

    def load_stats(self, stage):
        return json.load(open(self.stats_path(stage), encoding="utf-8"))

    def inputs(self, src):
        """出典の入力ファイル (絶対パス, 記録用の data/ からの相対パス)。"""
        if src["kind"] == "casual":
            return []  # 親の出典(from)の文書から選ぶので、自分の入力は無い
        if src["kind"] == "llmjp":
            local = self.recipe["llmjp"]["local"]
            fetch = json.load(open(os.path.join(self.data, local, "FETCH.json"), encoding="utf-8"))
            files = fetch["selected"][f"{self.recipe['name']}-{self.recipe['version']}"][src["name"]]
            rels = [f"{local}/{f}" for f in files]
        else:
            rels = src["local_files"]
        out = []
        for rel in rels:
            p = os.path.join(self.data, rel)
            if not os.path.exists(p):
                sys.exit(f"入力が無い: {p}(先に python -m dejerine.fetch)")
            out.append((p, rel))
        return out


def s1_files(ctx, src_name=None):
    pat = os.path.join(ctx.work, "s1", src_name or "*", "*.parquet")
    return sorted(glob.glob(pat))


def s2_of(ctx, s1):
    name = os.path.basename(os.path.dirname(s1))
    return os.path.join(ctx.work, "s2", name, os.path.basename(s1))


# --- clean ------------------------------------------------------------------

def _clean_job(job):
    src, path, rel, out = job
    if os.path.exists(out) and (not src.get("boilerplate") or os.path.exists(out + ".lines.npy")):
        return src["name"], json.load(open(out + ".json"))
    reader = sources.READERS[src["kind"]]
    cleaner = sources.CLEANERS.get(src.get("cleaner"))
    counts = collections.Counter()
    lines = []
    rows = {k: [] for k in S1.names}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    writer = pq.ParquetWriter(out + ".tmp", S1, compression="zstd")

    def flush():
        if rows["id"]:
            writer.write_table(pa.table(rows, schema=S1))
            for v in rows.values():
                v.clear()

    for d in reader(path, rel):
        counts["read_docs"] += 1
        counts["read_chars"] += len(d["text"])
        t = d["text"]
        if cleaner:
            t = cleaner(t)
        t = T.normalize(t)
        if not t:
            counts["drop_empty"] += 1
            continue
        rows["id"].append(f"{src['name']}:{d['id']}")
        rows["text"].append(t)
        rows["url"].append(d["url"])
        rows["date"].append(d["date"])
        rows["meta"].append(json.dumps(d["meta"], ensure_ascii=False, default=str) if d["meta"] else None)
        if src.get("boilerplate"):
            lines.extend({T.line_hash(x) for x in t.split("\n") if x.strip()})
        counts["docs"] += 1
        counts["chars"] += len(t)
        if len(rows["id"]) >= WEB_BATCH:
            flush()
    flush()
    writer.close()
    if src.get("boilerplate"):
        np.save(out + ".lines.npy", np.array(lines, dtype=np.uint64))
    json.dump(dict(counts), open(out + ".json", "w"))
    os.replace(out + ".tmp", out)
    return src["name"], dict(counts)


def stage_clean(ctx):
    jobs = []
    for src in ctx.recipe["source"]:
        for i, (path, rel) in enumerate(ctx.inputs(src)):
            jobs.append((src, path, rel, os.path.join(ctx.work, "s1", src["name"], f"{i:04d}.parquet")))
    jobs.sort(key=lambda j: -os.path.getsize(j[1]))  # 大きいものから始めると終わりが揃う
    stats = collections.defaultdict(collections.Counter)
    with Pool(ctx.workers) as pool:
        for name, c in pool.imap_unordered(_clean_job, jobs):
            stats[name].update(c)
            print(f"clean {name}: {stats[name]['docs']:,} 文書", flush=True)
    files = {src["name"]: [rel for _, rel in ctx.inputs(src)] for src in ctx.recipe["source"]}
    ctx.save_stats("clean", {"sources": {k: dict(v) for k, v in stats.items()}, "inputs": files})


# --- boiler -----------------------------------------------------------------

def stage_boiler(ctx):
    """行のハッシュを上位 4 bit で 16 に分け、分けたものごとに数える(全部を一度にメモリに載せない)。"""
    k = ctx.recipe["boiler_min_docs"]
    paths = sorted(glob.glob(os.path.join(ctx.work, "s1", "*", "*.lines.npy")))
    found = []
    for b in range(16):
        parts = []
        for p in paths:
            h = np.load(p, mmap_mode="r")
            parts.append(np.asarray(h[(h >> np.uint64(60)) == np.uint64(b)]))
        h = np.concatenate(parts) if parts else np.zeros(0, np.uint64)
        u, c = np.unique(h, return_counts=True)
        found.append(u[c >= k])
        print(f"boiler {b + 1}/16: 行 {len(u):,} 種のうち {len(found[-1]):,} 種が定型文", flush=True)
    boiler = np.sort(np.concatenate(found))
    np.save(os.path.join(ctx.work, "boiler.npy"), boiler)
    ctx.save_stats("boiler", {"min_docs": k, "lines": int(len(boiler))})


# --- refine -----------------------------------------------------------------

_g = {}


def _refine_init(work, recipe, banned):
    _g["recipe"] = recipe
    _g["banned"] = banned
    p = os.path.join(work, "boiler.npy")
    _g["boiler"] = np.load(p) if os.path.exists(p) else np.zeros(0, np.uint64)
    _g["mh"] = T.MinHasher(recipe["seed"])


def _in_sorted(arr, h):
    if not len(arr):
        return np.zeros(len(h), bool)
    i = np.searchsorted(arr, h)
    i[i == len(arr)] = 0
    return arr[i] == h


def _refine_text(src, t, r, counts):
    """1 文書の定型文除去・質の検査・評価データとの重なりの除去。捨てるなら None。"""
    original = len(t)
    if src.get("boilerplate") and len(_g["boiler"]):
        lines = t.split("\n")
        hs = np.array([T.line_hash(x) if x.strip() else 0 for x in lines], dtype=np.uint64)
        hit = _in_sorted(_g["boiler"], hs) & (hs != 0)
        if hit.any():
            counts["boiler_lines"] += int(hit.sum())
            counts["boiler_chars"] += sum(len(x) for x, h in zip(lines, hit) if h)
            t = T.BLANKS.sub("\n\n", "\n".join(x for x, h in zip(lines, hit) if not h)).strip()
    reason = None
    if len(t) < r["min_chars"]:
        reason = "short"
    else:
        hira, ja = T.char_stats(T.codepoints(t))
        if ja < r["min_japanese"]:
            reason = "not_japanese"
        elif hira < r["min_hiragana"]:
            reason = "few_hiragana"
        else:
            ls = [x for x in t.split("\n") if len(x.strip()) >= DUP_LINE_MIN]
            if len(ls) >= 5 and 1 - len(set(ls)) / len(ls) > src.get("max_dup_lines", r["max_dup_lines"]):
                reason = "repetitive"
    if reason is None:
        t, n = T.drop_contaminated(t, _g["banned"], r["decontam_ngram"])
        if n:
            counts["decontam_docs"] += 1
            counts["decontam_sentences"] += n
            if len(t) < r["min_chars"]:
                reason = "short_after_decontam"
    if reason:
        counts["drop_" + reason] += 1
        counts["drop_" + reason + "_chars"] += original
        return None
    return t


def _refine_job(job):
    src, s1, s2, groups = job
    if os.path.exists(s2):
        return src["name"], json.load(open(s2 + ".json"))
    r = _g["recipe"]
    counts = collections.Counter()
    out = {k: [] for k in DOC.names}
    bands = []
    os.makedirs(os.path.dirname(s2), exist_ok=True)
    writer = pq.ParquetWriter(s2 + ".tmp", DOC, compression="zstd")
    for batch in pq.ParquetFile(s1).iter_batches(batch_size=WEB_BATCH, row_groups=groups):
        for row in batch.to_pylist():
            t = _refine_text(src, row["text"], r, counts)
            if t is None:
                continue
            out["id"].append(row["id"])
            out["text"].append(t)
            out["source"].append(src["name"])
            out["license"].append(src["license"])
            out["url"].append(row["url"])
            out["date"].append(row["date"])
            out["meta"].append(row["meta"])
            out["chars"].append(len(t))
            bands.append(_g["mh"].bands_of(t))
            counts["docs"] += 1
            counts["chars"] += len(t)
        writer.write_table(pa.table(out, schema=DOC))
        for v in out.values():
            v.clear()
    writer.close()
    np.save(s2 + ".bands.npy", np.array(bands, dtype=np.uint64).reshape(-1, _g["mh"].bands))
    json.dump(dict(counts), open(s2 + ".json", "w"))
    os.replace(s2 + ".tmp", s2)
    return src["name"], dict(counts)


def eval_texts(ctx, entries):
    """評価データの文章を (文章, 役割) で。役割は "target"(変換の正解・問題文)か "context"(前置きの文脈)。kind:
    ajimee   AJIMEE-Bench の evaluation_items.json(original_text・expected_output は target、context_text は context)
    segments make_homophone_data.py の形の jsonl(segments[].surface は target、context は context)
    jsonl    1 行 1 件の jsonl。fields(既定 ["text"])に書いた欄は target、context_fields に書いた欄は context
             (欄の値が文字列の配列でもよい)
    lines    1 行 1 文のテキスト(target)
    """
    def values(x, keys):
        for k in keys:
            v = x.get(k)
            if isinstance(v, str):
                yield v
            elif isinstance(v, list):
                yield from (y for y in v if isinstance(y, str))

    for d in entries:
        path = os.path.join(ctx.data, d["path"])
        if not os.path.exists(path):
            sys.exit(f"評価データが無い: {path}")
        kind = d["kind"]
        if kind == "ajimee":
            for x in json.load(open(path, encoding="utf-8")):
                yield x["original_text"], "target"
                yield x.get("context_text") or "", "context"
                for y in x["expected_output"]:
                    yield y, "target"
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                if kind == "lines":
                    yield line.rstrip("\n"), "target"
                    continue
                if not line.strip():
                    continue
                x = json.loads(line)
                if kind == "segments":
                    yield x.get("context", ""), "context"
                    yield "".join(s["surface"] for s in x["segments"]), "target"
                elif kind == "jsonl":
                    for v in values(x, d.get("fields", ["text"])):
                        yield v, "target"
                    for v in values(x, d.get("context_fields", [])):
                        yield v, "context"
                else:
                    sys.exit("知らない評価データの形式: " + kind)


def _hash_texts(ctx, texts):
    n = ctx.recipe["decontam_ngram"]
    hs = [T.ngram_hashes(T.codepoints(T.strip_space(T.normalize(t))), n, mix=False) for t in texts if t]
    return np.unique(np.concatenate(hs)) if hs else np.zeros(0, np.uint64)


def eval_ngrams(ctx, entries=None):
    """評価データの n 文字の並びのハッシュ。(target の並び, context だけに出る並び)、どちらもソート済み"""
    entries = ctx.recipe.get("decontam", []) if entries is None else entries
    pairs = list(eval_texts(ctx, entries))
    target = _hash_texts(ctx, [t for t, role in pairs if role == "target"])
    context = _hash_texts(ctx, [t for t, role in pairs if role == "context"])
    return target, np.setdiff1d(context, target, assume_unique=True)


def _count_job(job):
    """1 ファイルの文書のうち、各ハッシュを含む文書の数"""
    path, = job
    keys, n = _g["keys"], _g["n"]
    counts = np.zeros(len(keys), np.int64)
    if not len(keys):
        return counts
    for batch in pq.ParquetFile(path).iter_batches(batch_size=WEB_BATCH, columns=["text"]):
        for t in batch.column(0).to_pylist():
            h = T.ngram_hashes(T.codepoints(T.strip_space(t or "")), n, mix=False)
            if not len(h):
                continue
            i = np.searchsorted(keys, h)
            i[i == len(keys)] = 0
            hit = np.unique(i[keys[i] == h])
            counts[hit] += 1
    return counts


def _count_init(keys, n):
    _g["keys"], _g["n"] = keys, n


def doc_counts(ctx, keys, files):
    """keys(ソート済みのハッシュ)のそれぞれを含む文書の数を、files 全体で数える"""
    total = np.zeros(len(keys), np.int64)
    with Pool(ctx.workers, initializer=_count_init, initargs=(keys, ctx.recipe["decontam_ngram"])) as pool:
        for i, c in enumerate(pool.imap_unordered(_count_job, [(f,) for f in files])):
            total += c
            if i % 50 == 0:
                print(f"evalfreq: {i + 1}/{len(files)} ファイル", flush=True)
    return total


def banned_ngrams(ctx, entries=None, counts=None):
    """除外に使う並び。target の並びはすべて。context だけに出る並びは、コーパスの
    decontam_common_docs 以上の文書に出るもの(決まり文句)を除く。counts は context の並びの文書数
    (無ければ context の並びもすべて使う = v2 までの動き)"""
    target, context = eval_ngrams(ctx, entries)
    k = ctx.recipe.get("decontam_common_docs", 0)
    if k and counts is not None:
        context = context[counts < k]
    return np.union1d(target, context)


def eval_record(ctx, entries):
    from .fetch import sha256
    return [{"path": d["path"], "kind": d["kind"], "sha256": sha256(os.path.join(ctx.data, d["path"]))}
            for d in entries]


def stage_evalfreq(ctx):
    """評価データの文脈にだけ出る並びが、コーパス(掃除の後、定型文除去の前)の何文書に出るかを数える。
    レシピに decontam_common_docs が無ければ何もしない。"""
    if not ctx.recipe.get("decontam_common_docs"):
        print("evalfreq: decontam_common_docs が無いので数えない", flush=True)
        return
    _, context = eval_ngrams(ctx)
    counts = doc_counts(ctx, context, s1_files(ctx))
    np.savez(os.path.join(ctx.work, "evalfreq.npz"), keys=context, counts=counts)
    k = ctx.recipe["decontam_common_docs"]
    ctx.save_stats("evalfreq", {"context_ngrams": int(len(context)), "common_docs": k,
                                "common_ngrams": int((counts >= k).sum())})
    print(f"evalfreq: 文脈だけの並び {len(context):,} 種のうち {int((counts >= k).sum()):,} 種が"
          f" {k} 文書以上に出る(除外に使わない)", flush=True)


def load_evalfreq(ctx):
    p = os.path.join(ctx.work, "evalfreq.npz")
    if not ctx.recipe.get("decontam_common_docs"):
        return None
    if not os.path.exists(p):
        sys.exit("evalfreq を先に流す(python -m dejerine.build evalfreq)")
    z = np.load(p)
    _, context = eval_ngrams(ctx)
    if not np.array_equal(z["keys"], context):
        sys.exit("評価データが evalfreq を数えた時と違う。evalfreq を流し直す")
    return z["counts"]


def stage_refine(ctx):
    banned = banned_ngrams(ctx, counts=load_evalfreq(ctx))
    print(f"評価データの {ctx.recipe['decontam_ngram']} 文字の並び: {len(banned):,} 種", flush=True)
    jobs = []
    for p in s1_files(ctx):
        src = ctx.sources[os.path.basename(os.path.dirname(p))]
        n = pq.ParquetFile(p).metadata.num_row_groups
        parts = max(1, min(n, math.ceil(os.path.getsize(p) / REFINE_CHUNK)))
        if parts == 1:
            jobs.append((src, p, s2_of(ctx, p), list(range(n)), os.path.getsize(p)))
            continue
        bounds = np.linspace(0, n, parts + 1).astype(int)
        base = s2_of(ctx, p)[: -len(".parquet")]
        for k in range(parts):
            groups = list(range(bounds[k], bounds[k + 1]))
            jobs.append((src, p, f"{base}-{k:03d}.parquet", groups, os.path.getsize(p) / parts))
    jobs.sort(key=lambda j: -j[4])  # 大きいものから始めると終わりが揃う
    jobs = [j[:4] for j in jobs]
    stats = collections.defaultdict(collections.Counter)
    with Pool(ctx.workers, initializer=_refine_init, initargs=(ctx.work, ctx.recipe, banned)) as pool:
        for name, c in pool.imap_unordered(_refine_job, jobs):
            stats[name].update(c)
            print(f"refine {name}: {stats[name]['docs']:,} 文書", flush=True)
    ctx.save_stats("refine", {"banned_ngrams": int(len(banned)),
                              "decontam_applied": eval_record(ctx, ctx.recipe.get("decontam", [])),
                              "sources": {k: dict(v) for k, v in stats.items()}})


# --- dedup ------------------------------------------------------------------

def s2_files(ctx):
    return sorted(glob.glob(os.path.join(ctx.work, "s2", "*", "*.parquet")))


def stage_dedup(ctx):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    files = s2_files(ctx)
    offsets, prio, chars, src_of = [0], [], [], []
    names = [s["name"] for s in ctx.recipe["source"]]
    for p in files:
        name = os.path.basename(os.path.dirname(p))
        c = pq.read_table(p, columns=["chars"]).column("chars").to_numpy()
        chars.append(c)
        prio.append(np.full(len(c), ctx.sources[name]["priority"], np.int16))
        src_of.append(np.full(len(c), names.index(name), np.int16))
        offsets.append(offsets[-1] + len(c))
    n = offsets[-1]
    chars, prio, src_of = np.concatenate(chars), np.concatenate(prio), np.concatenate(src_of)
    print(f"dedup: {n:,} 文書", flush=True)
    edges_a, edges_b = [], []
    nb = np.load(files[0] + ".bands.npy", mmap_mode="r").shape[1] if files else 0
    for b in range(nb):
        key = np.concatenate([np.asarray(np.load(p + ".bands.npy", mmap_mode="r")[:, b]) for p in files])
        order = np.argsort(key, kind="stable")
        k = key[order]
        same = np.nonzero(k[1:] == k[:-1])[0]
        edges_a.append(order[same])
        edges_b.append(order[same + 1])
        print(f"dedup バンド {b + 1}/{nb}: 同じハッシュの組 {len(same):,}", flush=True)
    a = np.concatenate(edges_a) if edges_a else np.zeros(0, np.int64)
    bb = np.concatenate(edges_b) if edges_b else np.zeros(0, np.int64)
    g = coo_matrix((np.ones(len(a), np.int8), (a, bb)), shape=(n, n)).tocsr()
    ncomp, comp = connected_components(g, directed=False)
    # まとまりごとに、priority が小さく、長い文書を 1 つ残す
    order = np.lexsort((-chars.astype(np.int64), prio, comp))
    first = np.ones(n, bool)
    first[1:] = comp[order][1:] != comp[order][:-1]
    keep = np.zeros(n, bool)
    keep[order[first]] = True
    np.save(os.path.join(ctx.work, "keep.npy"), keep)
    json.dump({"files": files, "offsets": offsets}, open(os.path.join(ctx.work, "keep.files.json"), "w"))
    # 出典ごとに、消えた文書が何の出典の文書と重なっていたか
    winner_src = np.empty(ncomp, np.int16)
    winner_src[comp[order[first]]] = src_of[order[first]]
    stats = {}
    for i, name in enumerate(names):
        sel = src_of == i
        lost = sel & ~keep
        by = collections.Counter(names[j] for j in winner_src[comp[lost]])
        stats[name] = {"docs": int(sel.sum()), "kept": int((sel & keep).sum()),
                       "chars": int(chars[sel].sum()), "kept_chars": int(chars[sel & keep].sum()),
                       "removed_as_duplicate_of": dict(by)}
        print(f"dedup {name}: {stats[name]['kept']:,}/{stats[name]['docs']:,} 文書を残す", flush=True)
    ctx.save_stats("dedup", {"docs": n, "components": int(ncomp), "sources": stats})


# --- pool -------------------------------------------------------------------

def split_of(doc_id, holdout):
    """文書 id のハッシュで train/dev/test を決める。レシピや混ぜ方が変わっても同じ文書は同じ側に入る。"""
    x = int(T.stable_hash(doc_id), 16) / 2**64
    return "test" if x < holdout else "dev" if x < 2 * holdout else "train"


def casual_sources(ctx):
    """{親の出典名: (casual の出典, しきい値)}"""
    out = {}
    for s in ctx.recipe["source"]:
        if s["kind"] == "casual":
            for parent in s["from"]:
                out[parent] = (s, s["min_casual"])
    return out


def _casual_job(job):
    path, = job
    out = path + ".casual.npy"
    if os.path.exists(out):
        return path
    scores = []
    for batch in pq.ParquetFile(path).iter_batches(batch_size=WEB_BATCH, columns=["text"]):
        for t in batch.column(0).to_pylist():
            sc, n = casual.casual_score(t or "")
            scores.append(sc if n >= 5 else 0.0)  # 文が 5 つ未満の文書は選ばない
    np.save(out + ".tmp.npy", np.array(scores, np.float32))
    os.replace(out + ".tmp.npy", out)
    return path


def stage_casual(ctx):
    parents = casual_sources(ctx)
    if not parents:
        print("casual: kind = \"casual\" の出典が無い", flush=True)
        return
    files = [p for p in s2_files(ctx) if os.path.basename(os.path.dirname(p)) in parents]
    with Pool(ctx.workers) as pool:
        for i, _ in enumerate(pool.imap_unordered(_casual_job, [(f,) for f in files])):
            if i % 20 == 0:
                print(f"casual: {i + 1}/{len(files)} ファイル", flush=True)


def stage_pool(ctx):
    keep = np.load(os.path.join(ctx.work, "keep.npy"))
    info = json.load(open(os.path.join(ctx.work, "keep.files.json")))
    holdout = ctx.recipe["holdout"]
    stats = collections.defaultdict(collections.Counter)
    held = {"dev": [], "test": []}
    parents = casual_sources(ctx)
    for p, lo, hi in zip(info["files"], info["offsets"], info["offsets"][1:]):
        name = os.path.basename(os.path.dirname(p))
        t = pq.read_table(p)
        if name in parents:
            # 話し言葉らしい文書は親の出典から外して casual の出典に回す(同じ文書を両方で使わない)
            csrc, th = parents[name]
            sc = np.load(p + ".casual.npy")
            if len(sc) != t.num_rows:
                sys.exit(f"casual の点数の数が合わない(casual を流し直す): {p}")
            k = np.asarray(keep[lo:hi])
            pick = k & (sc >= th)
            ct = t.filter(pa.array(pick))
            ct = ct.set_column(ct.schema.get_field_index("source"), "source",
                               pa.array([csrc["name"]] * ct.num_rows, pa.string()))
            dest = ctx.path("pool", csrc["name"], f"{name}-{os.path.basename(p)}")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            split = np.array([split_of(i, holdout) for i in ct.column("id").to_pylist()])
            pq.write_table(ct.filter(pa.array(split == "train")), dest, compression="zstd", row_group_size=10_000)
            for s_ in ("dev", "test"):
                part = ct.filter(pa.array(split == s_))
                held[s_].append(part)
                stats[csrc["name"]][s_ + "_docs"] += part.num_rows
            tr = ct.filter(pa.array(split == "train"))
            stats[csrc["name"]]["train_docs"] += tr.num_rows
            stats[csrc["name"]]["train_chars"] += int(pc.sum(tr.column("chars")).as_py() or 0)
            t = t.filter(pa.array(k & ~pick))
        else:
            t = t.filter(pa.array(keep[lo:hi]))
        split = np.array([split_of(i, holdout) for i in t.column("id").to_pylist()])
        dest = ctx.path("pool", name, os.path.basename(p))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        pq.write_table(t.filter(pa.array(split == "train")), dest, compression="zstd", row_group_size=10_000)
        for s in ("dev", "test"):
            part = t.filter(pa.array(split == s))
            held[s].append(part)
            stats[name][s + "_docs"] += part.num_rows
        tr = t.filter(pa.array(split == "train"))
        stats[name]["train_docs"] += tr.num_rows
        stats[name]["train_chars"] += int(pc.sum(tr.column("chars")).as_py() or 0)
    for s, parts in held.items():
        tbl = pa.concat_tables(parts) if parts else DOC.empty_table()
        tbl = tbl.take(pa.array(np.argsort([T.stable_hash(i) for i in tbl.column("id").to_pylist()])))
        pq.write_table(tbl, ctx.path(f"{s}.parquet"), compression="zstd", row_group_size=10_000)
    ctx.save_stats("pool", {k: dict(v) for k, v in stats.items()})
    for name, c in stats.items():
        print(f"pool {name}: train {c['train_docs']:,} 文書 {c['train_chars'] / 1e6:,.0f}M 字", flush=True)


# --- decontam(あとから足した評価データ) -----------------------------------

def applied_evals(ctx):
    """もう除外に使った評価データ。refine で使ったものと、この段階で使ったもの。"""
    p = ctx.stats_path("decontam")
    if os.path.exists(p):
        return ctx.load_stats("decontam")["applied"]
    refine = ctx.load_stats("refine")
    if "decontam_applied" in refine:
        return refine["decontam_applied"]
    # 記録を残す前の版の refine は、ajimee と segments の形だけを扱えた。その時のレシピの評価データはそれで全部
    return eval_record(ctx, [d for d in ctx.recipe.get("decontam", []) if d["kind"] in ("ajimee", "segments")])


def _decontam_job(job):
    path, = job
    r = _g["recipe"]
    tbl = pq.read_table(path)
    texts = tbl.column("text").to_pylist()
    keep, new_text, counts = [], [], collections.Counter()
    for t in texts:
        t2, n = T.drop_contaminated(t, _g["banned"], r["decontam_ngram"])
        if n:
            counts["docs"] += 1
            counts["sentences"] += n
            counts["chars"] += len(t) - len(t2)
        if len(t2) < r["min_chars"]:
            counts["dropped_docs"] += 1
            keep.append(False)
            continue
        keep.append(True)
        new_text.append(t2)
    if counts["docs"]:
        tbl = tbl.filter(pa.array(keep))
        tbl = tbl.set_column(tbl.schema.get_field_index("text"), "text", pa.array(new_text, pa.string()))
        tbl = tbl.set_column(tbl.schema.get_field_index("chars"), "chars",
                             pa.array([len(x) for x in new_text], pa.int32()))
        pq.write_table(tbl, path + ".tmp", compression="zstd", row_group_size=10_000)
        os.replace(path + ".tmp", path)
    return path, dict(counts)


def stage_decontam(ctx):
    """レシピの [[decontam]] に足した評価データのうち、まだ使っていないものと重なる文を pool・dev・test から消す。

    新しい評価データ(例えば新しいベンチマーク)ができたら、レシピに足して
    python -m dejerine.build decontam mix card と流せば、refine からやり直さずに済む。
    """
    applied = applied_evals(ctx)
    done = {(a["path"], a["sha256"]) for a in applied}
    current = eval_record(ctx, ctx.recipe.get("decontam", []))
    new = [d for d, rec in zip(ctx.recipe.get("decontam", []), current) if (rec["path"], rec["sha256"]) not in done]
    stats = ctx.load_stats("decontam") if os.path.exists(ctx.stats_path("decontam")) else {"applied": applied, "runs": []}
    if not new:
        print("decontam: 新しい評価データは無い", flush=True)
        ctx.save_stats("decontam", stats)
        return
    files = sorted(glob.glob(ctx.path("pool", "*", "*.parquet"))) + [ctx.path("dev.parquet"), ctx.path("test.parquet")]
    counts = None
    if ctx.recipe.get("decontam_common_docs"):
        # 文脈の決まり文句を除くため、新しい評価データの文脈の並びを pool で数える(refine の evalfreq と同じ考え方)
        counts = doc_counts(ctx, eval_ngrams(ctx, new)[1], files)
    banned = banned_ngrams(ctx, new, counts)
    print(f"decontam: 新しい評価データ {len(new)} 件、{len(banned):,} 種の並び", flush=True)
    by = collections.defaultdict(collections.Counter)
    with Pool(ctx.workers, initializer=_refine_init, initargs=(ctx.work, ctx.recipe, banned)) as pool:
        for path, c in pool.imap_unordered(_decontam_job, [(f,) for f in files]):
            key = os.path.basename(os.path.dirname(path)) if os.sep + "pool" + os.sep in path else os.path.basename(path)
            by[key].update(c)
    # pool の量が変わったので、mix が読む train の量を数え直す
    pool_stats = ctx.load_stats("pool")
    for name in pool_stats:
        paths = sorted(glob.glob(ctx.path("pool", name, "*.parquet")))
        pool_stats[name]["train_docs"] = sum(pq.ParquetFile(p).metadata.num_rows for p in paths)
        pool_stats[name]["train_chars"] = int(sum(
            pc.sum(pq.read_table(p, columns=["chars"]).column("chars")).as_py() or 0 for p in paths))
    ctx.save_stats("pool", pool_stats)
    stats["applied"] = applied + [rec for rec in current if (rec["path"], rec["sha256"]) not in done]
    stats["runs"].append({"at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
                          "evals": [rec for rec in current if (rec["path"], rec["sha256"]) not in done],
                          "banned_ngrams": int(len(banned)), "removed": {k: dict(v) for k, v in by.items()}})
    ctx.save_stats("decontam", stats)
    for k, v in sorted(by.items()):
        print(f"decontam {k}: {v['sentences']:,} 文を消した({v['docs']:,} 文書)", flush=True)


# --- mix --------------------------------------------------------------------

def plan_mix(ctx):
    """出典ごとの量と繰り返しの回数を決める。

    全体の文字数 = min(max_chars, 出典ごとの「使える量 × 繰り返しの上限 ÷ 比率」)。いちばん先に
    上限に当たる出典が全体を決める。
    """
    r = ctx.recipe
    pool = ctx.load_stats("pool")
    avail = {s["name"]: pool.get(s["name"], {}).get("train_chars", 0) for s in r["source"]}
    limits, cap = {}, {}
    for s in r["source"]:
        ep = min(r["max_epochs"], s.get("max_epochs", r["max_epochs"]))
        cap[s["name"]] = avail[s["name"]] * ep
        if not s.get("best_effort"):
            limits[s["name"]] = cap[s["name"]] / s["ratio"]
    binding = min(limits, key=limits.get)
    total = limits[binding]
    if r["max_chars"]:
        total = min(total, r["max_chars"])
    plan = {}
    for s in r["source"]:
        # best_effort の出典(小さい会話コーパス)は全体の量を決めない。足りなければ繰り返しの上限まで使い、比率を下回る
        target = min(total * s["ratio"], cap[s["name"]]) if s.get("best_effort") else total * s["ratio"]
        plan[s["name"]] = {"available_chars": avail[s["name"]], "target_chars": int(target),
                           "epochs": target / avail[s["name"]] if avail[s["name"]] else 0}
    return {"total_chars": int(total), "binding_source": binding, "sources": plan}


def stage_mix(ctx):
    """混ぜ方: 出典ごとに、使う文書の写し(繰り返し分を含む)を周ごとに並べる(1 周目を全部並べてから 2 周目)。
    周の中の順番は無作為。それを文字数で 0〜1 の時刻に伸ばし、全出典を時刻順に並べてシャードに切る。

    こうすると、どのシャードも比率どおりに混ざり、同じ文書の写しは離れたシャードに入る。
    さらに、先頭から何シャード取っても、その量での比率どおり・繰り返し最少の混ぜ方になる。
    """
    r = ctx.recipe
    plan = plan_mix(ctx)
    rng = np.random.default_rng(r["seed"])
    total = plan["total_chars"]
    nshard = max(1, math.ceil(total / r["shard_chars"]))
    copies = []  # (file_idx, row, epoch, time)
    files = []
    for s in r["source"]:
        name = s["name"]
        paths = sorted(glob.glob(ctx.path("pool", name, "*.parquet")))
        if not paths:
            continue
        chars = [pq.read_table(p, columns=["chars"]).column("chars").to_numpy() for p in paths]
        fidx = np.concatenate([np.full(len(c), len(files) + i, np.int32) for i, c in enumerate(chars)])
        rows = np.concatenate([np.arange(len(c), dtype=np.int64) for c in chars])
        files += paths
        chars = np.concatenate(chars).astype(np.int64)
        target = plan["sources"][name]["target_chars"]
        seq_f, seq_r, seq_e, seq_c = [], [], [], []
        need, epoch = target, 0
        while need > 0:
            perm = rng.permutation(len(chars))
            cum = np.cumsum(chars[perm])
            take = perm if cum[-1] <= need else perm[: int(np.searchsorted(cum, need)) + 1]
            seq_f.append(fidx[take])
            seq_r.append(rows[take])
            seq_e.append(np.full(len(take), epoch, np.int16))
            seq_c.append(chars[take])
            need -= int(chars[take].sum())
            epoch += 1
        c = np.concatenate(seq_c)
        cum = np.cumsum(c)
        t = (cum - c / 2) / cum[-1]
        copies.append((np.concatenate(seq_f), np.concatenate(seq_r), np.concatenate(seq_e), t))
        plan["sources"][name]["copies"] = int(len(c))
        plan["sources"][name]["used_chars"] = int(cum[-1])
        print(f"mix {name}: {cum[-1] / 1e6:,.0f}M 字 / {plan['sources'][name]['epochs']:.2f} 周", flush=True)
    f = np.concatenate([x[0] for x in copies])
    row = np.concatenate([x[1] for x in copies])
    ep = np.concatenate([x[2] for x in copies])
    t = np.concatenate([x[3] for x in copies])
    shard = np.minimum((t * nshard).astype(np.int64), nshard - 1)

    tmp = ctx.path("train.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    order = np.argsort(f, kind="stable")
    bounds = np.searchsorted(f[order], np.arange(len(files) + 1))
    writers = {}
    for i, p in enumerate(files):
        sel = order[bounds[i]:bounds[i + 1]]
        if not len(sel):
            continue
        tbl = pq.read_table(p).take(pa.array(row[sel]))
        tbl = tbl.append_column("epoch", pa.array(ep[sel], pa.int16()))
        tbl = tbl.append_column("_t", pa.array(t[sel]))
        sh = shard[sel]
        for k in np.unique(sh):
            part = tbl.filter(pa.array(sh == k))
            if k not in writers:
                writers[k] = pq.ParquetWriter(os.path.join(tmp, f"{k:05d}.parquet"), part.schema, compression="zstd")
            writers[k].write_table(part)
        print(f"mix 振り分け {i + 1}/{len(files)}", flush=True)
    for w in writers.values():
        w.close()

    out = ctx.path("train")
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    shard_stats = []
    for k in range(nshard):
        p = os.path.join(tmp, f"{k:05d}.parquet")
        tbl = pq.read_table(p)
        tbl = tbl.take(pc.sort_indices(tbl, [("_t", "ascending")])).drop_columns(["_t"])
        tbl = tbl.cast(TRAIN)
        name = f"train-{k:05d}-of-{nshard:05d}.parquet"
        pq.write_table(tbl, os.path.join(out, name), compression="zstd", row_group_size=10_000)
        by = collections.Counter()
        for s, c in zip(tbl.column("source").to_pylist(), tbl.column("chars").to_pylist()):
            by[s] += c
        shard_stats.append({"file": name, "docs": tbl.num_rows, "chars": dict(by)})
    shutil.rmtree(tmp)
    plan["shards"] = shard_stats
    ctx.save_stats("mix", plan)
    print(f"mix: {nshard} シャード、{total / 1e9:.2f}B 字(上限を決めた出典: {plan['binding_source']})", flush=True)


# --- card -------------------------------------------------------------------

def git_info():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "dejerine"], cwd=root, capture_output=True,
                               text=True).stdout.strip()
        return {"commit": head, "dirty": bool(dirty)}
    except OSError:
        return {"commit": None, "dirty": None}


def file_sha(ctx, rel):
    from .fetch import sha256
    return sha256(os.path.join(ctx.data, rel))


def stage_card(ctx):
    r = ctx.recipe
    clean, refine, dedup, pool, mix = (ctx.load_stats(s) for s in ("clean", "refine", "dedup", "pool", "mix"))
    fetch = json.load(open(os.path.join(ctx.data, r["llmjp"]["local"], "FETCH.json"), encoding="utf-8"))
    inputs = {}
    for s in r["source"]:
        items = []
        for rel in clean["inputs"][s["name"]] + s.get("provenance", []):
            key = rel.split(r["llmjp"]["local"] + "/", 1)[-1]
            known = fetch["files"].get(key)
            items.append({"path": rel, **(known or {"bytes": os.path.getsize(os.path.join(ctx.data, rel)),
                                                    "sha256": file_sha(ctx, rel)})})
        inputs[s["name"]] = items
    evals = applied_evals(ctx)
    import numpy
    import scipy
    manifest = {
        "name": r["name"], "version": r["version"],
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
        "code": git_info(),
        "environment": {"python": sys.version.split()[0], "platform": platform.platform(),
                        "numpy": numpy.__version__, "pyarrow": pa.__version__, "scipy": scipy.__version__},
        "recipe": r,
        "llmjp": {"repo": fetch["repo"], "commit": fetch["commit"]},
        "inputs": inputs,
        "decontam": evals,
        "stages": {"clean": clean["sources"], "refine": refine, "dedup": dedup, "pool": pool,
                   "decontam": ctx.load_stats("decontam") if os.path.exists(ctx.stats_path("decontam")) else None},
        "mix": mix,
    }
    with open(ctx.path("manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    shutil.copy(ctx.recipe_path, ctx.path("recipe.toml"))
    with open(ctx.path("README.md"), "w", encoding="utf-8") as f:
        f.write(card_text(manifest))
    print("card: manifest.json と README.md を書いた", flush=True)


def card_text(m):
    r, mix = m["recipe"], m["mix"]
    lines = [
        f"# {r['name']} v{r['version']}",
        "",
        "日本語の事前学習用テキスト。複数の公開コーパスを掃除し、出典をまたいで重複を除き、決めた比率で混ぜて"
        "全体をシャッフルしたもの。",
        "",
        f"- 作成: {m['built_at']} UTC、コード {m['code']['commit']}" + ("(未コミットの変更あり)" if m['code']['dirty'] else ""),
        f"- 学習用: {mix['total_chars'] / 1e9:.2f}B 字、{len(mix['shards'])} シャード(`train/`)",
        f"- 量の上限を決めた出典: {mix['binding_source']}(繰り返し {r['max_epochs']} 周まで)",
        "",
        "## 出典と比率",
        "",
        "| 出典 | 比率 | 使える量 | 使った量 | 周 | ライセンス |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for s in r["source"]:
        p = mix["sources"][s["name"]]
        lic = s["license"] + (f"({s['license_note']})" if s.get("license_note") else "")
        lines.append(f"| {s['name']} | {s['ratio'] * 100:g}% | {p['available_chars'] / 1e6:,.0f}M 字 | "
                     f"{p.get('used_chars', 0) / 1e6:,.0f}M 字 | {p['epochs']:.2f} | {lic} |")
    lines += [
        "",
        "## ファイル",
        "",
        "- `train/train-XXXXX-of-NNNNN.parquet`: 学習用。どのシャードも上の比率で混ざっている。先頭から k シャードを"
        "取れば、その量での比率どおり・繰り返し最少の部分集合になる(繰り返しは後ろのシャードに回してある)。",
        "- `dev.parquet`・`test.parquet`: 文書 id のハッシュで分けた検証用・試験用(各出典の約 "
        f"{r['holdout'] * 100:g}%)。比率では混ぜていない。学習用とは重複除去の後で分けたので、ほぼ同じ文書も入らない。",
        "- `pool/<出典>/`: 掃除と重複除去をした後の、繰り返し・比率を適用する前の文書。別の比率で混ぜ直すときに使う。",
        "- `manifest.json`: レシピ、入力ファイルの SHA-256、コードのコミット、環境、各段階で消えた量、シャードごとの内訳。",
        "",
        "列: `id`(出典名:出典内の id)、`text`、`source`、`license`、`url`、`date`、`meta`(出典ごとの付加情報の JSON)、"
        "`chars`(文字数)、`epoch`(train のみ。何周目の写しか、0 始まり)。",
        "",
        "## 処理",
        "",
        "1. 出典ごとの掃除(国会会議録は名簿や罫線を捨てて発言だけ、青空文庫は著作権切れの新字新仮名のみ)",
        "2. 正規化: 改行の統一、NFC、制御文字の除去、行頭の Markdown 見出し記号の除去。全角・半角は変えない",
        f"3. 定型文の除去: Web 系の出典で {r['boiler_min_docs']} 文書以上に出てくる行を消す",
        f"4. 質の検査: {r['min_chars']} 字未満、日本語の文字が {r['min_japanese']:.0%} 未満、ひらがなが "
        f"{r['min_hiragana']:.0%} 未満、同じ行が {r['max_dup_lines']:.0%} を超える文書を捨てる",
        f"5. 評価データとの重なりの除去: 空白を除いて {r['decontam_ngram']} 文字続けて同じ文を消す"
        "(文の区切りはかっこの中の「。」では切らない)" + (
            f"。ただし評価データの文脈にだけ出る並びのうち、コーパスの {r['decontam_common_docs']} 文書以上に出るもの"
            "(決まり文句)は使わない。正解の文の並びはすべて使う" if r.get("decontam_common_docs") else ""),
        "6. 重複除去: 文字 5-gram の MinHash(16 バンド × 8 行)で全出典をまたいでほぼ同じ文書をまとめ、"
        "priority の高い出典の、長い 1 文書を残す",
        "7. 混ぜる: 出典ごとに周ごとに無作為に並べ、文字数で時刻に伸ばして全出典を時刻順に並べ、シャードに切る",
    ] + [
        f"- {s['name']} は {', '.join(s['from'])} の文書のうち、話し言葉らしさ(dejerine/casual.py: 話し言葉らしい"
        f"終わり方の文の割合)が {s['min_casual']} 以上のものを、親の出典から外して集めた出典"
        for s in r["source"] if s["kind"] == "casual"
    ] + [
        "",
        "## 除外に使った評価データ",
        "",
    ] + [f"- `{d['path']}`({d['kind']}、SHA-256 `{d['sha256'][:16]}…`)" for d in m["decontam"]] + [
        "",
        "新しい評価データができたら、`recipe.toml` の `[[decontam]]` に足して "
        "`python -m dejerine.build decontam mix card` を流す(足した分だけを pool・dev・test から消して混ぜ直す)。",
        "",
        "## ライセンス",
        "",
        "出典ごとのライセンスに従う(各文書の `license` 列)。CC BY 4.0・ODC-BY の出典は、使うときに出典の表示が要る。"
        "Wikipedia(CC BY-SA)を含めて学習した重みは CC BY-SA として扱う。含めたくないときは `source != 'wikipedia'` で除く。"
        "文書の著作権は原則として元の著者にある。",
        "",
        "## 読み方",
        "",
        "```python",
        "import pyarrow.dataset as ds",
        "train = ds.dataset('train', format='parquet')",
        "for batch in train.to_batches(columns=['text', 'source']):",
        "    ...",
        "# Hugging Face datasets: load_dataset('parquet', data_files={'train': 'train/*.parquet', 'dev': 'dev.parquet'})",
        "```",
        "",
    ]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stages", nargs="*", default=["all"])
    ap.add_argument("--data", default="data")
    ap.add_argument("--recipe", default=os.path.join(os.path.dirname(__file__), "recipe.toml"))
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    args = ap.parse_args()
    ctx = Ctx(args)
    todo = STAGES if args.stages == ["all"] else args.stages
    for s in todo:
        if s not in STAGES:
            sys.exit("知らない段階: " + s)
        t0 = time.time()
        print(f"== {s}", flush=True)
        globals()["stage_" + s](ctx)
        print(f"== {s} 終わり({(time.time() - t0) / 60:.1f} 分)", flush=True)


if __name__ == "__main__":
    main()

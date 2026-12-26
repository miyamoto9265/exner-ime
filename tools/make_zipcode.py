"""郵便番号 → 住所の辞書 (assets/zipcode.json.gz) を、日本郵便の公開データから作る。

Mozc (MODULE.bazel) と同じスナップショット(日本郵便株式会社が公開する郵便番号データ KEN_ALL.CSV / JIGYOSYO.CSV、
著作権を主張しない公開データ)を取り、都道府県＋市区町村を番号で表す圧縮 JSON にして保存する。
実行時は 7 桁の郵便番号(100-0001 や 1000001)が変換されたときだけ遅延読み込みする。
"""
import argparse
import csv
import gzip
import io
import json
import os
import re
import unicodedata
import urllib.request
import zipfile

ZIP_COMMIT = "621d059fbcbfae17bfca15b439692bae934268c3"
KEN_ALL_URL = f"https://github.com/hiroyuki-komatsu/japanpost_zipcode/raw/{ZIP_COMMIT}/ken_all.zip"
JIGYOSYO_URL = f"https://github.com/hiroyuki-komatsu/japanpost_zipcode/raw/{ZIP_COMMIT}/jigyosyo.zip"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "zipcode.json.gz")

# KEN_ALL の町域名で住所に含めない定型文
IGNORE_TOWN = ("以下に掲載がない場合", "の次に番地がくる場合", "一円")


def _clean_town(town):
    if any(town.endswith(s) for s in IGNORE_TOWN):
        if town == "以下に掲載がない場合" or town.endswith("の次に番地がくる場合"):
            return ""
        if town.endswith("一円") and len(town) > 2:
            # 「○○村一円」「○○町一円」の「一円」だけは地名ではない注記(ただし固有名詞「一円」は除く)
            return ""
    # 括弧内の番地・階数注記(「（次のビルを除く）」「（１〜３丁目）」など)を取り除く
    town = re.sub(r"（.*）$", "", town)
    town = re.sub(r"\(.*\)$", "", town)
    return unicodedata.normalize("NFKC", town)


def _fetch_csv(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=30).read()
    zf = zipfile.ZipFile(io.BytesIO(raw))
    name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
    text = zf.read(name).decode("cp932", errors="replace")
    return list(csv.reader(io.StringIO(text)))


def build(ken_rows, jig_rows):
    by_code = {}
    for row in ken_rows:
        if len(row) < 9:
            continue
        code = row[2].strip()
        if not (len(code) == 7 and code.isdigit()):
            continue
        pref = unicodedata.normalize("NFKC", row[6].strip())
        city = unicodedata.normalize("NFKC", row[7].strip())
        raw_town = row[8].strip()
        # 複数行に分割された長い括弧注記の続き行(閉じ括弧しかない・開き括弧がない途中行)は飛ばす
        if ("）" in raw_town and "（" not in raw_town) or (")" in raw_town and "(" not in raw_town):
            continue
        town = _clean_town(raw_town)
        addr = pref + city + town
        lst = by_code.setdefault(code, [])
        if addr and addr not in lst:
            lst.append(addr)

    for row in jig_rows:
        if len(row) < 8:
            continue
        code = row[7].strip()
        if not (len(code) == 7 and code.isdigit()):
            continue
        pref = unicodedata.normalize("NFKC", row[3].strip())
        city = unicodedata.normalize("NFKC", row[4].strip())
        town = unicodedata.normalize("NFKC", row[5].strip())
        bldg = unicodedata.normalize("NFKC", row[6].strip())
        name = unicodedata.normalize("NFKC", row[2].strip())
        # 事業所個別郵便番号は住所を先頭、事業所名付きを 2 番目に入れる
        addr = pref + city + town
        lst = by_code.setdefault(code, [])
        if addr and addr not in lst:
            lst.append(addr)
        full = f"{addr}{bldg} {name}".strip() if (bldg or name) else addr
        if full and full not in lst and len(full) <= 48:
            lst.append(full)

    # 都道府県＋市区町村の共通接頭辞をテーブル化して容量を縮める
    prefixes = {}
    prefix_list = []
    compact = {}
    for r in ken_rows:
        if len(r) >= 9:
            pc = unicodedata.normalize("NFKC", (r[6] + r[7]).strip())
            if pc and pc not in prefixes:
                prefixes[pc] = len(prefix_list)
                prefix_list.append(pc)
    for r in jig_rows:
        if len(r) >= 8:
            pc = unicodedata.normalize("NFKC", (r[3] + r[4]).strip())
            if pc and pc not in prefixes:
                prefixes[pc] = len(prefix_list)
                prefix_list.append(pc)

    # 先頭一致で最長の接頭辞 ID に置き換える: [prefix_id, 残り]
    sorted_pcs = sorted(prefixes.items(), key=lambda kv: -len(kv[0]))
    by_head = {}
    for pc, idx in sorted_pcs:
        by_head.setdefault(pc[:2], []).append((pc, idx))

    for code, addrs in sorted(by_code.items()):
        enc = []
        for a in addrs[:6]:
            pid, rest = -1, a
            for pc, idx in by_head.get(a[:2], ()):
                if a.startswith(pc):
                    pid, rest = idx, a[len(pc):]
                    break
            enc.append([pid, rest] if pid >= 0 else a)
        compact[code] = enc
    return {"prefixes": prefix_list, "codes": compact}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()
    ken = _fetch_csv(KEN_ALL_URL)
    jig = _fetch_csv(JIGYOSYO_URL)
    data = build(ken, jig)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(args.out, "wb", compresslevel=9) as f:
        f.write(raw)
    print(args.out, os.path.getsize(args.out) // 1024, "KB",
          "prefixes=", len(data["prefixes"]), "codes=", len(data["codes"]))


if __name__ == "__main__":
    main()

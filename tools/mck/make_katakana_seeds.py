"""カタカナ語と同じ読みの漢字語の組を Mozc 辞書から作る(カタカナ変換の大問の種)。

機械的な候補: 読みが同じで、片方が外来語らしいカタカナ(長音・小書き・ヴを含む)、もう片方が常用漢字の一般語。
手で足した組(CURATED: タイ/対、カン/缶 など)は、両方の表記が Mozc 辞書で同じ読みにあることを確かめる。
バラ/薔薇 のような同じ語の表記違いや、辞書のごみ(タスク/助く)は機械では除けないので、
--judge で Claude に「別の語か」を判定させて落とし、ついでに追加の組を提案させる(提案も辞書で読みを確かめる)。
判定の呼び出しは <out>.calls.jsonl に記録する。

使い方: python tools/mck/make_katakana_seeds.py <Mozc 辞書フォルダー> --joyo joyo.txt --out seeds_katakana.jsonl [--judge]
"""
import argparse
import glob
import json
import os
import re
import sys
import uuid

KATA = re.compile(r"^[ァ-ヴー]{2,}$")
LOAN = re.compile(r"[ーァィゥェォャュョッヴ]")
CURATED = [("クラス", "暮らす"), ("サイド", "再度"), ("ジム", "事務"), ("テラス", "照らす"), ("マイル", "参る"),
           ("タイ", "対"), ("バン", "番"), ("カン", "缶"), ("ビン", "便"), ("ピン", "品"), ("メン", "面"), ("ラン", "欄"),
           ("キー", "気"), ("セル", "競る"), ("アイス", "愛す"), ("キス", "期す"), ("マス", "増す"),
           ("コマ", "駒"), ("ノリ", "海苔"), ("ゴマ", "胡麻"), ("ソバ", "側"), ("カキ", "柿"), ("タコ", "凧"),
           ("イカ", "以下"), ("トリ", "取り"), ("サル", "去る"), ("カメ", "瓶"), ("クモ", "雲"), ("ハチ", "八"),
           ("キク", "聞く"), ("ナシ", "無し"), ("モモ", "腿"), ("マツ", "待つ"), ("スギ", "過ぎ"), ("カエル", "帰る"),
           ("ブリ", "振り"), ("シカ", "歯科"), ("コイ", "恋"), ("ハエ", "映え"), ("ノミ", "飲み"), ("キジ", "記事"),
           ("タカ", "高"), ("ツル", "釣る"), ("サギ", "詐欺"), ("ゾウ", "像"), ("ツユ", "梅雨"), ("アカ", "赤"),
           ("ダニ", "谷"), ("カビ", "華美"), ("クマ", "隈"), ("リス", "利子"), ("キロ", "帰路"), ("メートル", "目盛る"),
           ("ソース", "相す"), ("ロス", "路"), ("パス", "派す"), ("バス", "場す"), ("ベル", "減る"), ("ペン", "変"),
           ("セット", "設と"), ("ライン", "来院"), ("サイン", "再認"), ("メール", "目入る"), ("ゲーム", "下務"),
           ("カード", "過度"), ("ホール", "放る"), ("ボール", "暴る"), ("ゴール", "強る"), ("コール", "凍る"),
           ("カバー", "過罵"), ("レース", "礼す"), ("ピース", "非す"), ("ケース", "消す"), ("ネット", "寝っと")]
KANJI = re.compile(r"[一-龥々]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dic_dir")
    ap.add_argument("--joyo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-cost", type=int, default=5000)
    ap.add_argument("--max-kanji-cost", type=int, default=5000)
    ap.add_argument("--judge", action="store_true", help="Claude に表記違い・ごみを落とさせ、追加の組を提案させる")
    args = ap.parse_args()
    joyo = set(ch for ch in open(args.joyo, encoding="utf-8").read() if not ch.isspace())
    pos = {}
    with open(os.path.join(args.dic_dir, "id.def"), encoding="utf-8") as f:
        for line in f:
            i, p = line.rstrip("\n").split(" ", 1)
            pos[i] = p
    LOAN = re.compile(r"[ーァィゥェォャュョッヴ]")

    def noun(lid):
        p = pos.get(lid, "")
        return p.startswith("名詞") and "固有名詞" not in p and "数" not in p and "接尾" not in p

    def common(lid):  # 漢字側: 固有名詞・数・接尾・付属語以外
        p = pos.get(lid, "")
        return (not any(x in p for x in ("固有名詞", "数", "接尾", "接頭")) and
                p.split(",")[0] in ("名詞", "動詞", "形容詞", "副詞", "連体詞", "感動詞"))

    best = {}
    lid_pos = {}
    for path in sorted(glob.glob(os.path.join(args.dic_dir, "dictionary*.txt"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                cols = line.rstrip("\n").split("\t")
                if len(cols) < 5:
                    continue
                reading, lid, rid, cost, surface = cols[:5]
                if KATA.match(surface):
                    if not noun(lid):
                        continue
                elif not common(lid):
                    continue
                cost = int(cost)
                k = (reading, surface)
                if k not in best or cost < best[k]:
                    best[k] = cost
                    lid_pos[k] = pos.get(lid, "")
    by = {}
    for (reading, surface), cost in best.items():
        by.setdefault(reading, []).append((surface, cost))
    HIRA_OK = set("うくぐすつぬぶむる")
    rows = []
    for reading, lst in by.items():
        if len(reading) < 2:
            continue
        katas = [(s, c) for s, c in lst if KATA.match(s) and LOAN.search(s) and c <= args.max_cost]
        kanjis = [(s, c) for s, c in lst if KANJI.search(s) and len(s) >= 1 and c <= args.max_kanji_cost
                  and all((ch in joyo) or not KANJI.match(ch) for ch in s) and not KATA.match(s)
                  and (not re.search(r"[ぁ-ん]$", s) or s[-1] in HIRA_OK or (s[-1] == "い" and lid_pos.get((reading, s), "").startswith("形容詞")))]
        if not katas or not kanjis:
            continue
        ks, kc = min(katas, key=lambda x: x[1])
        js, jc = min(kanjis, key=lambda x: x[1])
        if len(js) < 2 and len(reading) < 2:
            continue
        rows.append({"a": ks, "b": js, "reading": reading, "cost_a": kc, "cost_b": jc, "type": "homophone",
                     "source": "Mozc dictionary_oss (katakana)", "rule": "katakana",
                     "note": f"「{ks}」はカタカナ語(外来語・生物名・俗語など)で、同じ読みの「{js}」とは別の語。"
                             "カタカナ語はカタカナで書く。同じ語の表記違い(バラ/薔薇)の場合はこの組を選ばない"})
    rows.sort(key=lambda r: max(r["cost_a"], r["cost_b"]))
    have = {(r["a"], r["b"]) for r in rows}
    surf = {}  # 表記 → 読みの集合(辞書全体、品詞を問わない)
    for path in sorted(glob.glob(os.path.join(args.dic_dir, "dictionary*.txt"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 5:
                    surf.setdefault(cols[4], set()).add(cols[0])

    def shared(a, b):
        r = surf.get(a, set()) & surf.get(b, set())
        return sorted(r)[0] if r else None

    def row(a, b, reading, source):
        return {"a": a, "b": b, "reading": reading, "cost_a": None, "cost_b": None, "type": "homophone",
                "source": source, "rule": "katakana",
                "note": f"「{a}」はカタカナ語(外来語・生物名・俗語など)で、同じ読みの「{b}」とは別の語。"
                        "カタカナ語はカタカナで書く。同じ語の表記違い(バラ/薔薇)の場合はこの組を選ばない"}

    for a, b in CURATED:
        if (a, b) in have:
            continue
        r = shared(a, b)
        if r is None:
            print("辞書で読みが揃わないので外す:", a, b, file=sys.stderr)
            continue
        rows.append(row(a, b, r, "curated (katakana)"))
    if args.judge:
        rows = judge(rows, surf, shared, row, args.out)
    with open(args.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(len(rows), "組")


JUDGE_PROMPT = """かな漢字変換の評価用に、「カタカナ語」と「同じ読みの漢字の語」の組を集めています。
次の各組について、カタカナ側が、漢字側とは別の語(外来語・生物名・俗語・単位など、カタカナで書くのが普通の語)かを判定してください。
落とすもの: 同じ語の表記違い(ネコ/猫、モノ/物、バラ/薔薇)、辞書のごみ・ふつう使わない語(タスク/助く、イス/医す)、どちらかが単独では文に出てこない形。
残すもの: 両方が普通の文に単独で出てくる別の語(クラス/暮らす、ビン/便、カン/缶、キロ/帰路)。

組:
{pairs}

さらに、同じ条件に合う組(カタカナ語／同じ読みの常用漢字の一般語)で、この一覧に無いものを 40 組ほど提案してください。読みが完全に同じ(長音・促音も含めて)組だけにします。

出力は JSON だけにする: {"keep": ["クラス/暮らす", ...], "drop": {"ネコ/猫": "表記違い", ...}, "propose": [["ライス", "礼す"], ...]}"""


def judge(rows, surf, shared, row, out):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from draft import call_anthropic, git_commit, now, parse_json, sha
    model = "claude-opus-5-5"
    prompt = JUDGE_PROMPT.replace("{pairs}", "\n".join(f"{r['a']}/{r['b']}" for r in rows))
    params = {"temperature": None, "max_tokens": 40000}
    rec = {"call_id": str(uuid.uuid4()), "provider": "anthropic", "model_requested": model, "params": params,
           "template": "katakana_judge", "prompt_sha256": sha(prompt), "prompt": prompt, "git_commit": git_commit(),
           "time_start": now()}
    raw, text, meta = call_anthropic(model, prompt, params)
    rec.update(meta, time_end=now(), response_raw=raw, response_text=text, response_sha256=sha(text))
    with open(out + ".calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    j = parse_json(text)
    keep = set(j.get("keep") or [])
    drop = j.get("drop") or {}
    kept = []
    for r in rows:
        k = f"{r['a']}/{r['b']}"
        if k in keep and k not in drop:
            r["judge"] = {"model": meta.get("model"), "call_id": rec["call_id"]}
            kept.append(r)
        else:
            print("判定で外す:", k, drop.get(k, ""), file=sys.stderr)
    have = {(r["a"], r["b"]) for r in kept}
    for a, b in j.get("propose") or []:
        if (a, b) in have or not KATA.match(a or "") or not KANJI.search(b or ""):
            continue
        rd = shared(a, b)
        if rd is None:
            print("提案だが辞書で読みが揃わない:", a, b, file=sys.stderr)
            continue
        r = row(a, b, rd, "claude-proposed (katakana)")
        r["judge"] = {"model": meta.get("model"), "call_id": rec["call_id"]}
        kept.append(r)
        have.add((a, b))
    return kept


if __name__ == "__main__":
    main()

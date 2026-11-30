"""出典ごとの読み込みと、出典に固有の掃除。

どの読み込みも {"id", "text", "url", "date", "meta"(dict)} を順に返す。id は出典の中で一意なもので、
build.py が「<出典名>:」を前に付ける。text はまだ正規化していない。
"""
import ast
import gzip
import json
import re
import zipfile

import pyarrow.parquet as pq

# --- 読み込み ---------------------------------------------------------------


def read_llmjp(path, rel):
    """LLM-jp Corpus の jsonl.gz。meta は Python の dict の repr(一重引用符)で入っている。"""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for lineno, line in enumerate(f):
            x = json.loads(line)
            meta = x.get("meta") or {}
            if isinstance(meta, str):
                try:
                    meta = ast.literal_eval(meta)
                except (ValueError, SyntaxError):
                    meta = {"raw": meta}
            meta.pop("dedup_meta", None)
            url = meta.pop("url", None)
            if isinstance(url, str):
                url = url.strip("<>")
            date = meta.pop("date", None)
            doc = meta.get("docId") or meta.get("issueID") or meta.get("LawNum") or meta.get("local_path")
            yield {
                "id": str(doc) if doc else f"{rel.split('/ja/', 1)[-1]}:{lineno}",
                "text": x["text"],
                "url": url,
                "date": str(date) if date else None,
                "meta": meta,
            }


def read_aozora(path, rel):
    """if001/aozorabunko-clean-sin。著作権が切れていて新字新仮名の作品だけを通す。底本などの注記(footnote)は本文に入れない。"""
    pf = pq.ParquetFile(path)
    for batch in pf.iter_batches(batch_size=1000, columns=["text", "footnote", "meta"]):
        for x in batch.to_pylist():
            m = x["meta"] or {}
            if m.get("作品著作権フラグ") != "なし" or m.get("文字遣い種別") != "新字新仮名":
                continue
            yield {
                "id": f"{m.get('人物ID')}-{m.get('作品ID')}",
                "text": x["text"],
                "url": m.get("図書カードURL"),
                "date": str(m["公開日"])[:10] if m.get("公開日") else None,
                "meta": {
                    "作品ID": m.get("作品ID"), "作品名": m.get("作品名"), "副題": m.get("副題"),
                    "著者": f"{m.get('姓') or ''}{m.get('名') or ''}", "人物ID": m.get("人物ID"),
                    "footnote": x.get("footnote"),
                },
            }


def read_wiki(path, rel):
    """tools/make_wiki_text.py の出力(id="wiki:<記事名>", text)。"""
    pf = pq.ParquetFile(path)
    for batch in pf.iter_batches(batch_size=1000, columns=["id", "text"]):
        for x in batch.to_pylist():
            title = x["id"].split(":", 1)[1]
            yield {
                "id": title,
                "text": x["text"],
                "url": "https://ja.wikipedia.org/wiki/" + title.replace(" ", "_"),
                "date": None,
                "meta": {"title": title},
            }


def read_realpersonachat(path, rel):
    """RealPersonaChat(名大、CC BY-SA 4.0)の GitHub の zip。1 対話を 1 文書にし、発話を 1 行ずつ並べる。"""
    with zipfile.ZipFile(path) as z:
        names = sorted(n for n in z.namelist() if "/dialogues/" in n and n.endswith(".json"))
        for n in names:
            x = json.loads(z.read(n).decode("utf-8"))
            utts = [u.get("text") or "" for u in x.get("utterances", [])]
            did = x.get("dialogue_id") or n.rsplit("/", 1)[-1][:-5]
            yield {"id": str(did), "text": "\n".join(u.strip() for u in utts if u.strip()), "url": None,
                   "date": None, "meta": {"interlocutors": x.get("interlocutors")}}


def read_jmultiwoz(path, rel):
    """JMultiWOZ(名大、CC BY-SA 4.0)の zip。1 対話を 1 文書にし、発話を 1 行ずつ並べる(train・dev・test 全部)。"""
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith("dialogues.json"))
        dialogues = json.loads(z.read(name).decode("utf-8"))
        for key in sorted(dialogues):
            d = dialogues[key]
            utts = [t.get("utterance") or "" for t in d.get("turns", [])]
            yield {"id": str(d.get("dialogue_name") or key), "text": "\n".join(u.strip() for u in utts if u.strip()),
                   "url": None, "date": None, "meta": {"dialogue_id": d.get("dialogue_id")}}


READERS = {"llmjp": read_llmjp, "aozora": read_aozora, "wiki": read_wiki,
           "realpersonachat": read_realpersonachat, "jmultiwoz": read_jmultiwoz}

# --- 出典に固有の掃除 -------------------------------------------------------

KOKKAI_RULE = re.compile(r"^[　 ]*[—―─－\-◇・…]{3,}")


def clean_kokkai(text):
    """国会会議録: 冒頭の出席者名簿などを捨て、最初の発言(○で始まる行)から残す。
    字下げの深い行(名簿・時刻・議事の見出し)と罫線も捨てる。発言の続きの行は全角空白 1 つで始まる。"""
    lines = text.split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith("○")), None)
    if start is None:
        return ""
    keep = []
    for line in lines[start:]:
        if line.startswith("　　　") or KOKKAI_RULE.match(line):
            continue
        keep.append(line)
    return "\n".join(keep)


CLEANERS = {"kokkai": clean_kokkai}


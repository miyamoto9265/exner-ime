"""日本語 Wikipedia のダンプから記事の本文を取り出し、tools/make_alpha_data.py が読める parquet にする。

取り出すのは標準名前空間の記事の地の文だけ。テンプレート、表、脚注、見出し、箇条書きは捨てる。
ウィキ記法の解析は簡易なので、記法の断片が少し残る(make_alpha_data.py の文字種と読みの検査で落ちる想定)。
Wikipedia の本文は CC BY-SA。これで学習した重みは CC BY-SA の別系統として扱う。

使い方: python tools/make_wiki_text.py data/wiki/jawiki-latest-pages-articles.xml.bz2 [--out data/wiki/jawiki.parquet]
出力の列: id("wiki:<記事名>")、text(本文)
"""
import argparse
import bz2
import re
import xml.etree.ElementTree as ET

import pyarrow as pa
import pyarrow.parquet as pq

BATCH = 10_000
COMMENT = re.compile(r"<!--.*?-->", re.S)
REF = re.compile(r"<ref\b[^>]*/>|<ref\b.*?</ref>", re.S | re.I)
BLOCK_TAG = re.compile(r"<(gallery|math|syntaxhighlight|source|code|pre|timeline|score|hiero)\b.*?</\1>", re.S | re.I)
TAG = re.compile(r"</?[a-zA-Z][^>]*>")
TEMPLATE = re.compile(r"\{\{[^{}]*\}\}")
TABLE = re.compile(r"\{\|.*?\|\}", re.S)
FILE_LINK = re.compile(r"\[\[(?:ファイル|画像|File|Image|Category|カテゴリ)\s*:[^\[\]]*(?:\[\[[^\[\]]*\]\][^\[\]]*)*\]\]", re.I)
LINK = re.compile(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]")
URL_LINK = re.compile(r"\[https?://[^\s\]]+\s*([^\]]*)\]")
QUOTES = re.compile(r"'{2,}")
SKIP_LINE = re.compile(r"^\s*(?:=|\*|#|;|:|\||!|\{|\}|\[\[)")


def plain(wikitext):
    s = COMMENT.sub("", wikitext)
    s = BLOCK_TAG.sub("", s)
    s = REF.sub("", s)
    s = TABLE.sub("", s)
    for _ in range(8):  # テンプレートは入れ子なので内側から消す
        s, n = TEMPLATE.subn("", s)
        if not n:
            break
    s = FILE_LINK.sub("", s)
    s = LINK.sub(r"\1", s)
    s = URL_LINK.sub(r"\1", s)
    s = TAG.sub("", s)
    s = QUOTES.sub("", s)
    return "\n".join(line.strip() for line in s.splitlines() if line.strip() and not SKIP_LINE.match(line))


def articles(path):
    with bz2.open(path, "rb") as f:
        root = None
        for event, el in ET.iterparse(f, events=("start", "end")):
            if root is None:
                root = el
                ns = el.tag.split("}")[0] + "}"
            if event == "end" and el.tag == ns + "page":
                if el.findtext(ns + "ns") == "0" and el.find(ns + "redirect") is None:
                    text = el.findtext(f"{ns}revision/{ns}text")
                    if text:
                        yield el.findtext(ns + "title"), text
                root.clear()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("--out", default="data/wiki/jawiki.parquet")
    args = ap.parse_args()
    schema = pa.schema([("id", pa.string()), ("text", pa.string())])
    ids, texts, n, chars = [], [], 0, 0
    with pq.ParquetWriter(args.out, schema, compression="zstd") as w:
        for title, text in articles(args.dump):
            body = plain(text)
            if not body:
                continue
            ids.append("wiki:" + title)
            texts.append(body)
            n += 1
            chars += len(body)
            if len(ids) >= BATCH:
                w.write_table(pa.table({"id": ids, "text": texts}, schema=schema))
                ids, texts = [], []
                print(n, "記事", chars, "文字", flush=True)
        if ids:
            w.write_table(pa.table({"id": ids, "text": texts}, schema=schema))
    print("合計", n, "記事", chars, "文字", flush=True)


if __name__ == "__main__":
    main()

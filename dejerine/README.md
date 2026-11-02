# Dejerine

いろいろなプロジェクトで使い回すための、日本語の事前学習用データセットを作るコード。
出典・比率・掃除の閾値はすべて `recipe.toml` に書く。

## 作り方

```
python -m dejerine.fetch            # LLM-jp Corpus v4 から必要なファイルを data/src/llm-jp-corpus-v4/ に取る(約 30GB)
python -m dejerine.build all        # data/dejerine/v<version>/ に作る
```

`build` は段階(clean → boiler → refine → dedup → pool → mix → card)ごとに `work/` へ書き出す。
止まったら同じコマンドで続きから動く。終わった後、`work/` は消してよい(数十 GB ある)。
必要なもの: Python 3.11 以上、numpy、pyarrow、scipy。

Wikipedia は `tools/make_wiki_text.py` で作った `data/wiki/jawiki.parquet` を、青空文庫は
`data/src/aozorabunko-clean-sin/` を読む(どちらも先に用意しておく)。

## 前のデータ(data/alpha)の反省とその対策

| 反省 | 対策 |
|---|---|
| シャードが出典ごとに固まっていた | 全出典を時刻順に並べてから切るので、どのシャードも比率どおりに混ざる |
| 混ぜ方を決めておらず、学習中の混ぜ方も局所的 | 比率をレシピで決め、全体を作るときにシャッフル済みにする。学習側で混ぜなくてよい |
| 短い学習では一部のシャードしか読まない | 先頭から k シャードを取れば、その量での比率どおり・繰り返し最少の部分集合になる |
| 元ファイルと環境の版の記録漏れ | 取得元のコミット、入力の SHA-256、コードのコミット、ライブラリの版を `manifest.json` に残す |
| FineWeb-2 の定型文・重複 | 多くの文書に出てくる行を消す。文字 5-gram の MinHash で出典をまたいで重複を除く |
| 括弧内の「。」で文が切れる | 文の区切り(`text.sentence_spans`)は括弧の中では切らない |
| Wikipedia と AJIMEE の重なり | 評価データと 13 文字続けて同じ文を、全出典から消す |

## 出力

`data/dejerine/v<version>/` の `README.md` に、量・比率・ライセンス・列の説明・読み方を書き出す。

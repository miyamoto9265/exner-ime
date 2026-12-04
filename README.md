<p align="center"><img src="assets/app.png" width="96" alt=""></p>

<h1 align="center">Exner IME</h1>
<p align="center">文脈で選ぶ日本語入力</p>

---

Exner IME は、Windows 用の日本語入力ソフト（IME）です。かな漢字変換の候補は Mozc の辞書から作り、どれを選ぶかを自作の変換モデル **Werni** が前後の文脈を読んで決めます。変換もモデルの推論も PC の中（CPU）だけで行い、入力した文章を外部に送りません。

- 明日、田中さんと **会う** ／ シャツがズボンに **合う**
- **昨日** 田中さんから電話があって ／ この **機能** は

> **English summary.** Exner IME is a Japanese input method for Windows, built as a personal project. A C++ TSF text service forwards keys to a Python engine. Candidates come from the Mozc dictionary lattice; a fine-tuned ModernBERT-Ja encoder (*Werni*) reads the reading, the preceding context and Mozc's draft, scores every edge of the lattice in one forward pass, and Viterbi picks the best path. It runs on CPU (int8 ONNX, about 16 ms for a 5–10 character reading). The repository also holds the data pipelines (*Dejerine*, *Cajal*), a homophone benchmark (*MCK*), and the training and evaluation tools.

個人で開発しているプロジェクトで、今も開発中です。

## 見どころ

| | 内容 |
|---|---|
| IME 本体 | Windows の入力の仕組み TSF（Text Services Framework）に載る DLL を C++ で書き、キーを名前付きパイプで Python の本体に渡す。ローマ字、文節の区切り直し、候補ウィンドウ、ユーザーの学習、記号・日付の候補などを持つ |
| 変換モデル Werni（推敲方式） | Mozc の 1 位を「下書き」にして、読み・前の文脈と一緒に encoder（[sbintuitions/modernbert-ja-310m](https://huggingface.co/sbintuitions/modernbert-ja-310m) を学習したもの）に読ませる。読みの文字位置ごとのベクトルと語のベクトルで、Mozc の辞書の候補の網（lattice、ありうる区切りと語の組み合わせを表すグラフ）の全部の辺に点数を付け、ビタビ（最良の道筋を求める動的計画法）で文節の区切りと語をまとめて決める。1 文字ずつ生成する方式ではないので、推論は 1 回で済む |
| 速さ | int8 に量子化した ONNX モデルを CPU で動かし、5〜10 字の読みで中央値 16ms（i5-14600K） |
| 学習データ | 使い回せる事前学習用データセット **Dejerine**（複数の公開コーパスから約 173 億字。文書ごとに出典とライセンスの印、重複・定型文の除去、評価セットと重なる文の除外）と、読みの付け方・表記の方針・同音異義語の扱いまで決め直した **Cajal** を自分で作った |
| 評価 | 同音異義語に絞った自作のベンチマーク **MCK**（同じ読みの語の組を「大問」にして、文脈あり・なしで測る。全文を人手で確認）、公開ベンチマーク AJIMEE-Bench、自分の実際の変換記録での対応のある検定 |
| 学習の基盤 | vast.ai と Modal の GPU を使い捨てで借り、Hugging Face 経由でデータと重みをやり取りする。途中で止まっても続きから再開できる |

名前は脳科学者から取っています（Exner、Broca、Wernicke、Dejerine、Cajal）。Broca は前の世代の変換エンジン（1 文字ずつ生成する方式）です。

## 結果

変換の 1 位が正解と一致した割合（%）。

| 方式 | AJIMEE-Bench | MCK-p1 大問（文脈あり） | MCK-p1 文（文脈あり） |
|---|---|---|---|
| Mozc 2.28（文脈は使わない） | — | 3.0 | 42.8 |
| Exner 0.3（Mozc ＋ GPT-2 で並べ替え） | 69.0 | — | — |
| Exner 0.4.0（Werni v1-dj3-2000k、配布中） | 82.5 | 72.8 | 87.3 |
| Werni v1-cj1-5000k（Cajal で追加学習、本体には未搭載） | 87.0 | 72.4 | 86.6 |

- MCK-p1 は MCK-Bench を作る途中の参考用のセット（98 大問・232 文）です。大問は、組の全文が正解のときだけ 1 点です
- 大きな生成型モデルを GPU で動かす IME はもっと高い点を出していますが、Exner は普通の PC の CPU で動くことを優先しています

## はじめる

1. [Releases](https://github.com/miyamoto9265/exner-ime/releases) から `exner-ime-<版>-setup.exe` を入れる
2. **Win+Space** で「Exner IME」を選ぶ

Werni のモデルはインストーラーに入れず、`%LOCALAPPDATA%\Exner IME\models\werni` に別に置きます（`python tools/export_werni.py --model <学習の出力> --out <置き場所> --int8 --blind tools/werni_blind/v1-dj3-2000k.json`）。モデルが無いときは、同梱の **exner-rerank-gpt2-small-ja-int8**（[rinna/japanese-gpt2-small](https://huggingface.co/rinna/japanese-gpt2-small)、MIT License、を変換候補の比較でファインチューニングし int8 にしたもの。rinna 社の公式モデルではありません）で候補を並べ替えます。

| キー | |
|---|---|
| 半角/全角 | 日本語 / 英字 |
| Space | 変換・次の候補 |
| Enter | 確定 |
| 1〜9 | 候補を選ぶ |
| ← → / Shift+← → | 文節の移動 / 区切り直し |
| Esc | ひらがなに戻す |
| F6 / F7 | ひらがな / カタカナ |
| F9 | AI のオン・オフ |
| zh / zj / zk / zl | ← ↓ ↑ → |

記号は読みで変換できます（「かっこ」→（）「」【】、「やじるし」→ ← ↑ → ↓ ⇒、「ねこ」→ 🐱 など）。数字は半角で入り、変換すると全角や漢数字を選べます。

## プライバシー

かな漢字変換もモデルによる選択も、この PC の中だけで行います。入力した文章を外部に送ることはありません。選び直した変換は、この PC に覚えておきます。

開発中の版は、変換の記録（打ったキー、読み、候補と選んだ順位、前の文脈、アプリ名、ウィンドウ名、確定後の手直し）を `%LOCALAPPDATA%\Exner IME\history\` に残します。設定画面の「変換を記録する」で切れます。集計は `python tools/exner_history_stats.py`（`--misses` で変換ミスらしいものを書き出す）。

## リポジトリの構成

| 場所 | 中身 |
|---|---|
| `tip/` | TSF の DLL（C++） |
| `src/exner/` | IME の本体（Python）。変換、Werni の実行部（`werni.py`、numpy ＋ ONNX Runtime）、候補ウィンドウ、設定、変換の記録 |
| `assets/symbols.json`、`tools/make_symbols.py` | 記号・絵文字・顔文字・単漢字の候補（Mozc のデータから作る。BSD 3-Clause） |
| `packaging/`、`build.ps1` | PyInstaller と Inno Setup でインストーラーを作る |
| `tests/` | 単体テスト |
| `dejerine/` | 事前学習用データセット Dejerine を作るコード（[README](dejerine/README.md)） |
| `tools/cajal/` | Cajal データ（読みの直し、表記の方針、同音異義語の組の扱い）を作るコード |
| `tools/train_werni.py`、`tools/export_werni.py` | Werni の学習と、本体で使う ONNX への書き出し |
| `tools/reader/` | 文脈で読みを決めるモデルの実験 |
| `tools/mck/` | ベンチマーク MCK を作り、採点するコード（[MCK-p1](tools/mck/MCK-p1/README.md)） |
| `tools/distill/` | 大きいモデルからの蒸留の実験 |
| `tools/vast/`、`tools/modal/` | クラウド GPU で学習を回す起動スクリプト |
| `tools/eval_*.py` | 評価（AJIMEE-Bench、MCK、Mozc や他モデルとの比較、速さ） |
| `docs/`、`CHANGELOG.md` | 開発記録と変更履歴 |

学習データ（コーパスと読み付きの例）と学習した重みは、このリポジトリに入れていません。

## 開発

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
winget install JRSoftware.InnoSetup MartinStorsjo.LLVM-MinGW.UCRT
.\.venv\Scripts\python -m unittest discover -s tests   # テスト
.\build.ps1                                            # dist\ にインストーラー
```

`tools/e2e.py` は、入力方式を Exner IME に切り替えて実際にキーを送る自動テストです（十数秒、画面とキーボードを使い、終わったら元の入力方式に戻します）。

同梱しているソフトウェアとデータのライセンスは [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt) にあります。

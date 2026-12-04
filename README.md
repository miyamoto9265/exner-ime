<p align="center"><img src="assets/app.png" width="96" alt=""></p>

<h1 align="center">Exner IME</h1>
<p align="center">文脈で選ぶ日本語入力</p>

---

変換も AI も、この PC の中で。同音異義語は、手元の言語モデルが前後の文から選びます。

- 明日、田中さんと **会う** ／ シャツがズボンに **合う**
- **昨日** 田中さんから電話があって ／ この **機能** は

## はじめる

1. [Releases](https://github.com/miyamoto9265/exner-ime/releases) から `exner-ime-<版>-setup.exe` を入れる
2. **Win+Space** で「Exner IME」を選ぶ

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

かな漢字変換も AI による並べ替えも、この PC の中だけで行います。入力した文章を外部に送ることはありません。選び直した変換は、この PC に覚えておきます。

開発中の版は、変換の記録（打ったキー、読み、候補と選んだ順位、前の文脈、アプリ名、ウィンドウ名、確定後の手直し）を `%LOCALAPPDATA%\Exner IME\history\` に残します。設定画面の「変換を記録する」で切れます。集計は `python tools/exner_history_stats.py`（`--misses` で変換ミスらしいものを書き出す）。

## AI のモデル

0.4 からの変換は **Werni**（推敲方式）で行います。Mozc の 1 位を下書きにして、読みと前の文脈と一緒にモデル（[sbintuitions/modernbert-ja-310m](https://huggingface.co/sbintuitions/modernbert-ja-310m) を学習したもの）に読ませ、Mozc の辞書の候補の網から、いちばん良い道筋を選びます。モデルはインストーラーに入れず、`%LOCALAPPDATA%\Exner IME\models\werni` に別に置きます（`python tools/export_werni.py --model <学習の出力> --out <置き場所> --int8 --blind tools/werni_blind/v1-dj3-2000k.json`）。CPU で動かします（int8 に量子化したモデルで、5〜10 字の読みなら 16ms ほど）。

Werni のモデルが無いときの並べ替えには **exner-rerank-gpt2-small-ja-int8**（約 160MB、インストーラに同梱）を使います。[rinna/japanese-gpt2-small](https://huggingface.co/rinna/japanese-gpt2-small)（MIT License）を、変換候補の比較でファインチューニングし、int8 にしたものです。rinna 社の公式モデルではありません。

- 学習と評価には、[CulturaX](https://huggingface.co/datasets/uonlp/CulturaX)（mC4 と OSCAR から作られたデータセット）の日本語の文章を使いました。学習データは配布していません
- 評価用の文章（約 2,000 文）では、同音異義語のある文節の正解率が、Mozc の1位のままの 89% から 93% に上がります
- 1文節の判断は 30〜100ms ほどで、通信はしません

## 開発

- `tip/` … Windows の入力方式 (TSF) の DLL。C++。キーを名前付きパイプで ExnerIME.exe に渡す
- `src/exner/` … 変換・AI・候補ウィンドウ。Python

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
winget install JRSoftware.InnoSetup MartinStorsjo.LLVM-MinGW.UCRT
.\.venv\Scripts\python -m unittest discover -s tests   # テスト
.\build.ps1                                            # dist\ にインストーラ
```

`tools/e2e.py` は、入力方式を Exner IME に切り替えて実際にキーを送る自動テストです（十数秒、画面とキーボードを使い、終わったら元の入力方式に戻します）。

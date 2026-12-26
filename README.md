<p align="center"><img src="assets/app.png" width="96" alt=""></p>

<h1 align="center">Exner IME</h1>
<p align="center">文脈で選ぶ日本語入力</p>

---

Exner IME は、Windows・macOS（Apple Silicon）・Linux（IBus）用の日本語入力ソフト（IME）です。かな漢字変換の候補は Mozc の辞書から作り、どれを選ぶかを自作の変換モデル **Exner LM** が前後の文脈を読んで決めます。変換もモデルの推論も端末の中（CPU）だけで行い、入力した文章を外部に送りません。

- 明日、田中さんと **会う** ／ シャツがズボンに **合う**
- **昨日** 田中さんから電話があって ／ この **機能** は

> **English summary.** Exner IME is a local, context-aware Japanese input method for Windows (TSF), macOS (Apple Silicon InputMethodKit), and Linux (IBus), licensed under the MIT License. Candidates come from the Mozc dictionary lattice; a fine-tuned ModernBERT-Ja encoder (*Exner LM*) reads the reading, the preceding context and Mozc's draft, scores every edge of the lattice in one forward pass, and Viterbi picks the best path. It runs entirely on CPU (int8 ONNX, about 16 ms for a 5–10 character reading, ~299 MB model bundle).

## 見どころ

| | 内容 |
|---|---|
| 3 OS 対応の IME 本体 | Windows は TSF（C++ DLL ＋ 名前付きパイプ）、macOS は InputMethodKit（Swift ＋ UNIX ドメインソケット）、Linux は IBus（Wayland / X11 対応）で動作する。ローマ字、文節の区切り直し、候補ウィンドウ、分割入力で組み立てた語の自動登録、記号・絵文字・日付の候補などを持つ |
| 変換モデル Exner LM（推敲方式） | Mozc の 1 位を「下書き」にして、読み・前の文脈と一緒に encoder（[sbintuitions/modernbert-ja-310m](https://huggingface.co/sbintuitions/modernbert-ja-310m) を学習したもの）に読ませる。読みの文字位置ごとのベクトルと語のベクトルで、Mozc の辞書の候補の網（lattice、ありうる区切りと語の組み合わせを表すグラフ）の全部の辺に点数を付け、ビタビ（最良の道筋を求める動的計画法）で文節の区切りと語をまとめて決める。1 文字ずつ生成する方式ではないので、推論は 1 回で済む |
| 速さと容量 | 本体・語彙埋め込みとも int8 量子化・未使用語彙削減した ONNX モデル（約 299 MB）を CPU で動かし、5〜10 字の読みで中央値 16ms（i5-14600K） |
| 自動ユーザー辞書登録 | 辞書にない語を分割入力や文節ごとの選び直しで組み立てたとき、読みと語を組にして自動で覚え、Exner LM の候補の網に入れて文脈に合わせて出す |
| 学習データと評価 | 複数の公開コーパスから重複・評価文を除き、読みの付け方・表記の方針・同音異義語の扱いまで整えたデータセットで累計 1,000 万ステップ学習。同音異義語に絞った自作ベンチマーク **MCK**（全文を人手で確認）、公開ベンチマーク AJIMEE-Bench、実際の変換記録での対応のある検定で評価 |

## 結果

変換の 1 位が正解と一致した割合（%）。

| 方式 | AJIMEE-Bench | MCK-p1 大問（文脈あり） | MCK-p1 文（文脈あり） |
|---|---|---|---|
| Mozc 2.28（文脈は使わない） | — | 3.0 | 42.8 |
| Exner 0.3（Mozc ＋ GPT-2 で並べ替え） | 69.0 | — | — |
| Exner 0.4.0 | 82.5 | 72.8 | 87.3 |
| **Exner 1.0.0（Exner LM v1.0）** | **88.5** | **74.2** | **87.0** |

- MCK-p1 は MCK-Bench フェーズ 1 の参考用のセット（98 大問・232 文）です。大問は、組の全文が正解のときだけ 1 点です（上の 88.5 / 74.2 / 87.0 は fp32 EMA 測定値）
- 大きな生成型モデルを GPU で動かす IME はもっと高い点を出していますが、Exner は普通の PC の CPU で動くことを優先しています

## はじめる

### 1. 本体の導入

- **Windows**: [exner.jp](https://exner.jp) から `exner-ime-1.0.0-setup.exe` を取ってきて入れ、**Win+Space** で「Exner IME」を選ぶ
- **macOS（Apple Silicon、macOS 13 以上）**: `exner-ime-1.0.0-macos-arm64.tar.gz` を展開して `./packaging/macos/build_macos.sh --install` を実行し、「システム設定 → キーボード → テキスト入力」から「Exner IME」を追加する
- **Linux（IBus、Wayland / X11）**: `exner-ime-1.0.0-linux.tar.gz` を展開して `./install.sh` を実行し、入力ソースから「日本語 (Exner IME)」を追加する

### 2. 変換モデル Exner LM

Exner LM はインストーラーに同梱されているので、別に入れる必要はありません。インストールすると、そのまま Exner LM で変換します。

自分で作ったモデルなどに差し替えるときは、次のフォルダーに置くと同梱のものより優先されます（`model.int8.onnx`・`tokenizer.json`・`exner-lm.json` が直下に入るように置く）。

| OS | 差し替えるときの置き場所 |
|---|---|
| Windows | `%LOCALAPPDATA%\Exner IME\models\exner-lm` |
| macOS | `~/Library/Application Support/ExnerIME/models/exner-lm` |
| Linux | `~/.local/share/exner-ime/models/exner-lm` |

| キー | 動作 |
|---|---|
| 半角/全角・Alt+\`・Ctrl+Space（US 配列・Mac・Linux） | 日本語 / 英字 |
| Space / Shift+Space | 変換・次の候補 / 前の候補（ATOK 風設定では次の候補） |
| Tab / Shift+Tab | 予測候補の選択・変換 / 前の候補 |
| Enter / Ctrl+↓ | 全文確定 / 注目文節まで部分確定（ATOK 風設定では ↓ でも部分確定） |
| 1〜9 / PageUp・PageDown | 候補を選ぶ / ページ送り |
| ← → / Shift+← → | 文節の移動 / 区切り直し（ATOK 風設定では ← → が区切り直し、Shift+← → が移動） |
| Ctrl+/（変換中） | 別の区切り案への切り替え（押すたびに次の案、最後は元に戻る） |
| Esc・BackSpace / Ctrl+BackSpace（確定直後） | ひらがなに戻す / 直前の確定を取り消して戻す |
| F6 / F7 / F8（Ctrl+U / I / O） | ひらがな / カタカナ / 半角カタカナ |
| F9 / F10（Ctrl+P / T） | 全角英数 / 半角英数（押すたびに 小文字 → 大文字 → 先頭だけ大文字） |
| Ctrl+F7（日本語入力中） | 単語登録（ユーザー辞書）を開く |
| zh / zj / zk / zl | ← ↓ ↑ → |

文字を入力していないときの Space で入る空白は、設定（macOS・Linux は入力メニュー）の「スペースの幅」で選べます。はじめの「自動」は全角で、直前の文字が半角のときだけ半角になります。Shift+Space は逆の幅になります。

記号は読みで変換できます（「かっこ」→（）「」【】〈〉、「やじるし」→ ← ↑ → ↓ ⇒、「ねこ」→ 🐱 など）。数字は半角で入り、変換すると全角や漢数字を選べます。

## プライバシー

かな漢字変換もモデルによる選択も、端末の中だけで行います。入力した文章を外部に送ることも、入力の記録（打った文章・キー・アプリ名・ウィンドウ名など）をファイルに残すこともありません。

Exner が通信するのは、新しい版があるかを確かめるときだけです（Windows・macOS・Linux とも `src/exner/updater.py`）。

- **確かめる**: 1 日 1 回まで、exner.jp の「最新の版の案内」（`https://exner.jp/download/latest.json`）を取ってきます。送るのは、HTTPS で必ず相手に届く接続元の IP アドレスと、User-Agent「Exner-IME」だけです。入力した文章・辞書・設定・版の番号・端末の識別子は送りません。設定（macOS は入力メニュー）の「更新を自動で確かめる」をオフにすると、問い合わせもしません。
- **更新する**: 通知や設定の「更新する」を押したときだけ、案内に書かれたインストーラーを exner.jp から取ってきます。案内に書かれた SHA-256 と一致しなければ使いません。Windows では、手元の AI モデルと辞書が新しい版と同じなら（手元のファイルの SHA-256 を確かめます）、それらを含まない小さいインストーラーを取り、モデルと辞書は今の版から写します。どちらを取るかは手元で決めるので、手元の情報は送りません。

端末に保存するのは、次のものだけです（場所は Windows の場合）。

| ファイル | 中身 | 消し方 |
|---|---|---|
| `%APPDATA%\Exner IME\user_dict.json` | 自分で選び直した変換（読みと選んだ語、選んだ回数） | 設定の「覚えた変換を消去」 |
| `%APPDATA%\Exner IME\user_words.json` | ユーザー辞書（自分で登録した語と、分割入力で組み立てて自動登録した語） | 「ユーザー辞書」の窓（Windows は通知領域の Exner のメニュー、macOS・Linux は入力メニューの「ユーザー辞書…」）。自動登録もそこで切れる |
| `%APPDATA%\Exner IME\settings.json` | 設定 | — |
| `%LOCALAPPDATA%\Exner IME\exner.log` | 動作のエラーだけ（入力した文章は書かない） | 消してかまわない |
| `%TEMP%\exner-ime-<版>-setup.exe`（小さい更新では `-update.exe`） | 「更新する」を押したときに取ってきたインストーラー | 消してかまわない |

文脈に合う候補を選ぶために、入力欄のカーソルの前の文章（最大 120 字）を読みますが、変換に使うだけでメモリーの外には残しません。

## リポジトリの構成

| 場所 | 中身 |
|---|---|
| `tip/` | Windows TSF の DLL（C++） |
| `src/exner/` | IME の本体（Python）。変換、Exner LM の実行部（`exner_lm.py`、numpy ＋ ONNX Runtime）、自動ユーザー辞書登録（`userwords.py`）、UNIX ソケットデーモン（`posix_ipc.py`）、Linux IBus エンジン（`ibus_main.py`）と Linux のユーザー辞書の窓（`dict_window.py`）、Windows UI・設定 |
| `packaging/macos/` | macOS（Apple Silicon）InputMethodKit フロントエンド（Swift）とビルド・導入スクリプト |
| `packaging/linux/` | Linux IBus コンポーネント定義と導入・パッケージ作成スクリプト |
| `packaging/`、`build.ps1` | Windows 用 PyInstaller・Inno Setup インストーラー作成。インストーラーの画面は `packaging/installer-ui/`（C# WPF、.NET Framework 4.8） |
| `assets/symbols.json`、`tools/make_symbols.py` | 記号・絵文字・顔文字・単漢字の候補（Mozc のデータから作る。BSD 3-Clause） |
| `tests/` | 単体テスト |
| `CHANGELOG.md` | 変更履歴 |

## 開発

```powershell
# Windows
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
winget install JRSoftware.InnoSetup MartinStorsjo.LLVM-MinGW.UCRT
.\.venv\Scripts\python -m unittest discover -s tests   # テスト
.\build.ps1                                            # dist\ にインストーラー
```

```bash
# macOS (Apple Silicon) / Linux
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests
```

## ライセンス

Exner IME のコードおよび別配布の変換モデル Exner LM の重みは **[MIT License](LICENSE)** です（Exner LM のベースモデル [sbintuitions/modernbert-ja-310m](https://huggingface.co/sbintuitions/modernbert-ja-310m) も MIT License）。同梱しているソフトウェアとデータのライセンス表示は [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt) にあります。

研究・ベンチマーク・ソフトウェアなどでコードや Exner LM の重みを使われた際は、義務ではありませんが Exner IME / Exner LM の名前やこのリポジトリへのリンクを紹介していただけると嬉しいです。

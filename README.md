<p align="center"><img src="assets/app.png" width="96" alt=""></p>

<h1 align="center">Exner IME</h1>
<p align="center">文脈で選ぶ日本語入力</p>

---

変換はこの PC の中で。迷う同音異義語だけ、AI が前後の文から選び直します。

- 明日、田中さんと **会う** ／ シャツがズボンに **合う**
- **昨日** 田中さんから電話があって ／ この **機能** は

## はじめる

1. [Releases](https://github.com/miyamoto9265/exner-ime/releases) から `exner-ime-<版>-setup.exe` を入れる
2. **Win+Space** で「Exner IME」を選ぶ
3. AI を使うなら、設定に OpenAI の API キーを入れる（なくても使えます）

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

## プライバシー

AI を使うときだけ、変換中の文と直前の文（最大 200 文字）を OpenAI に送ります。入力した文章は記録しません。API キーは Windows の資格情報マネージャーに保存します。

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

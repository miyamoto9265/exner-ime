<p align="center"><img src="assets/app.png" width="96" alt=""></p>

<h1 align="center">Sakiyomi</h1>
<p align="center">文脈で選ぶ日本語入力</p>

---

変換はこの PC の中で。迷う同音異義語だけ、AI が前後の文から選び直します。

- 明日、田中さんと **会う** ／ シャツがズボンに **合う**
- **昨日** 田中さんから電話があって ／ この **機能** は

## はじめる

1. [Releases](https://github.com/miyamoto9265/ai-ime/releases) から `Sakiyomi-<版>-setup.exe` を入れる
2. **半角/全角** か **Ctrl+Shift+Space** でオン・オフ
3. AI を使うなら、設定に OpenAI の API キーを入れる（なくても使えます）

| キー | |
|---|---|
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

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m unittest discover -s tests   # テスト
$env:PYTHONPATH = "src"; .\.venv\Scripts\python -m sakiyomi   # 起動
.\build.ps1                                            # dist\ にインストーラ (Inno Setup 6 が必要)
```

`tools/e2e.py` は実際にキーを送って確かめる自動テストです（数秒間、画面とキーボードを使います）。

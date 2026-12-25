"""設定・保存先・ログ。"""
import json
import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler

from . import APP_NAME

_home = os.environ.get("EXNER_HOME")  # テスト用に保存先を差し替える
if _home:
    ROAMING = LOCAL = _home
elif sys.platform == "win32":
    ROAMING = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
    LOCAL = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
elif sys.platform == "darwin":
    ROAMING = LOCAL = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "ExnerIME")
else:
    ROAMING = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "exner-ime")
    LOCAL = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "exner-ime")
SETTINGS_PATH = os.path.join(ROAMING, "settings.json")
DICT_PATH = os.path.join(ROAMING, "user_dict.json")
USER_WORDS_PATH = os.path.join(ROAMING, "user_words.json")  # 登録した語(userwords.py)
LOG_PATH = os.path.join(LOCAL, "exner.log")

DEFAULTS = {
    "ai_enabled": True,  # 手元のモデルで、文脈に合う順に並べ替える
    "start_on": True,    # 日本語入力から始める
    "welcomed": False,
    # Exner LM を動かす先: cpu、gpu(DirectML)、auto(GPU があれば GPU)。RTX 3060 の DirectML は CPU の約 2 倍遅かった
    # (短い読みの中央値 77ms 対 37ms、2026-11-10)ので、既定は cpu
    "lm_device": "cpu",
    # これだけの分、変換していなければ Exner LM を手放してメモリを返す(0 なら手放さない)。次のキーで裏で読み直す
    # (読み直しは 0.6〜0.75 秒。手放すとプライベートメモリが約 430MB → 約 120MB、2026-12-20 PC で測定)
    "lm_release_minutes": 10,
    # 分割入力で組み立てた語(辞書にない語)を、読みと組にして自動で登録する(userwords.py)
    "user_words_auto": True,
    # ライブ変換: Space を押さなくても、打つそばから漢字かな交じりに変換して見せる(Enter で確定、Space で候補)
    "live_conversion": False,
    # かな入力: JIS キーボードのかなの刻印どおりに打つ(オフならローマ字入力)
    "kana_input": False,
    # ライブ変換で、最後のキーからこれだけ待って変換する(ミリ秒)。遅い PC で打鍵中の変換を減らすなら大きく
    "live_delay_ms": 30,
    # 1 日 1 回、exner.jp に新しい版があるかを聞く(updater.py。送るものはそこに書いてある)
    "update_check": True,
    "update_checked_at": 0,
    # 候補ウィンドウの大きさ(CANDIDATE_SIZES のキー)。文字・行の高さ・幅をまとめて何倍にするか
    "candidate_size": "medium",
    # 日本語入力がオンで、入力中でないときの Space で入る空白(SPACE_MODES のキー)。Shift+Space はその逆の幅。
    # auto: 全角。ただし直前の文字が半角なら半角
    "space_mode": "auto",
}

SPACE_MODES = (("auto", "自動"), ("full", "全角"), ("half", "半角"))

# 候補ウィンドウの大きさの選択肢: (キー, 画面に出す名前, 標準に掛ける倍率)。
# 標準(1.0)は今までの大きさ(Windows は幅 104・行 22 に 1.15 を掛けたもの、mac は文字 13.5pt)
CANDIDATE_SIZES = (("small", "小", 0.85), ("medium", "標準", 1.0), ("large", "大", 1.2), ("xlarge", "特大", 1.4))


def candidate_zoom(key):
    """候補ウィンドウの大きさのキーを倍率にする。知らないキーは標準(1.0)。"""
    return next((z for k, _, z in CANDIDATE_SIZES if k == key), 1.0)


def resource_path(*parts):
    """同梱ファイルの場所。exe のときは展開先、開発中はリポジトリのルートから。"""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, *parts)


class Settings:
    def __init__(self, path=SETTINGS_PATH):
        self.path = path
        self.lock = threading.Lock()
        self.data = dict(DEFAULTS)
        try:
            with open(path, encoding="utf-8") as f:
                self.data.update(json.load(f))
        except (OSError, ValueError):
            pass

    def __getitem__(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key, value):
        with self.lock:
            self.data[key] = value
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)


class NoDataFormatter(logging.Formatter):
    """例外は種類と場所(スタックトレース)だけを書き、メッセージは書かない。例外のメッセージには
    読みや候補など入力した文字が入ることがあるため。"""

    def formatException(self, ei):
        import traceback
        return "".join(traceback.format_tb(ei[2])) + ei[0].__name__


def setup_logging():
    """エラーだけを記録する。入力した文章は書かない。"""
    os.makedirs(LOCAL, exist_ok=True)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=512_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(NoDataFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if sys.stderr is not None and os.environ.get("EXNER_DEBUG"):
        root.addHandler(logging.StreamHandler())

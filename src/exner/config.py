"""設定・保存先・ログ。"""
import json
import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler

from . import APP_NAME

_home = os.environ.get("EXNER_HOME")  # テスト用に保存先を差し替える
ROAMING = _home or os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
LOCAL = _home or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
SETTINGS_PATH = os.path.join(ROAMING, "settings.json")
DICT_PATH = os.path.join(ROAMING, "user_dict.json")
USER_WORDS_PATH = os.path.join(ROAMING, "user_words.json")  # 登録した語(userwords.py)
LOG_PATH = os.path.join(LOCAL, "exner.log")

DEFAULTS = {
    "ai_enabled": True,  # 手元のモデルで、文脈に合う順に並べ替える
    "start_on": True,    # 日本語入力から始める
    "welcomed": False,
    # 変換の記録(history.py)。入力した文章も残す。開発中の版だけ既定でオン。公開するときは False にする
    "history_enabled": True,
    # Werni を動かす先: cpu、gpu(DirectML)、auto(GPU があれば GPU)。RTX 3060 の DirectML は CPU の約 2 倍遅かった
    # (短い読みの中央値 77ms 対 37ms、2026-11-10)ので、既定は cpu
    "werni_device": "cpu",
    # 分割入力で組み立てた語(辞書にない語)を、読みと組にして自動で登録する(userwords.py)
    "user_words_auto": True,
    # ライブ変換: Space を押さなくても、打つそばから漢字かな交じりに変換して見せる(Enter で確定、Space で候補)
    "live_conversion": False,
    # ライブ変換で、最後のキーからこれだけ待って変換する(ミリ秒)。遅い PC で打鍵中の変換を減らすなら大きく
    "live_delay_ms": 30,
}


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


def setup_logging():
    """エラーだけを記録する。入力した文章は書かない。"""
    os.makedirs(LOCAL, exist_ok=True)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=512_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if sys.stderr is not None and os.environ.get("EXNER_DEBUG"):
        root.addHandler(logging.StreamHandler())

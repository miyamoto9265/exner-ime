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
LOG_PATH = os.path.join(LOCAL, "exner.log")
OLD_NAME = "Sakiyomi"  # 0.2 までの名前


def migrate_old_name():
    """旧名のフォルダー(設定・覚えた変換)があれば、新しい名前に移す。"""
    if _home:
        return
    for new in (ROAMING, LOCAL):
        old = os.path.join(os.path.dirname(new), OLD_NAME)
        if os.path.isdir(old) and not os.path.exists(new):
            try:
                os.rename(old, new)
            except OSError:
                pass

DEFAULTS = {
    "ai_enabled": True,  # AI で並べ替える(API キーがあるときだけ効く)
    "start_on": True,    # 日本語入力から始める
    "welcomed": False,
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

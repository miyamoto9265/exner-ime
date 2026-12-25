"""テストが本人のユーザー辞書・覚えた変換(user_words.json・user_dict.json)を読み書きしないよう、一時フォルダーに向ける。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import engine  # noqa: E402

_home = tempfile.mkdtemp(prefix="exner-test-")
engine.DICT_PATH = os.path.join(_home, "user_dict.json")
engine.USER_WORDS_PATH = os.path.join(_home, "user_words.json")

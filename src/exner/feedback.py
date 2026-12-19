"""ご意見・不具合の報告: 既定のブラウザーで exner.jp のフォームを開くだけ。

アプリ自身は通信しない。URL に付けるのは版と OS の種類だけで、入力した文章・辞書・設定は付けない。
"""
import platform
import sys
import webbrowser

from . import __version__

FEEDBACK_URL = "https://exner.jp/feedback"


def os_name():
    if sys.platform == "win32":
        try:
            return "win11" if sys.getwindowsversion().build >= 22000 else "win10"
        except AttributeError:
            return "win"
    if sys.platform == "darwin":
        return "mac"
    return "linux" if sys.platform.startswith("linux") else platform.system().lower() or "other"


def feedback_url():
    return f"{FEEDBACK_URL}?v={__version__}&os={os_name()}"  # 値は英数字と . だけなので符号化は要らない


def open_feedback():
    webbrowser.open(feedback_url())

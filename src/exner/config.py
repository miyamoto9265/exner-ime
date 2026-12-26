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
ROMAJI_TABLE_PATH = os.path.join(ROAMING, "romaji_table.tsv")  # カスタムローマ字表(無ければ標準)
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
    # ライブ変換で長い文(28文字以上)を打ち続けているときに、確定が固まった先頭文節を自動確定するか
    "live_auto_commit": True,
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
    # ---- 1.5.0: キー操作とオン/オフ切り替え
    # Ctrl+Space で日本語/英字を切り替えるか: auto(US 配列または macOS/Linux で有効)、on(常に有効)、off(無効)
    "toggle_ctrl_space": "auto",
    # Shift+CapsLock(および英数キー 0xF0)で日本語/英字を切り替えるか
    "toggle_shift_caps": True,
    # 変換/無変換キーの役割: standard(変換=再変換)、mac(無変換=英字オフ / 変換=日本語オン)
    "henkan_muhenkan_mode": "standard",
    # 左右の Alt(macOS は左右の Option または Command)の単押しで英字/日本語を切り替えるか: off / alt
    "alt_tap_mode": "off",
    # キー設定プリセット: google(Google 日本語入力風)、msime(Microsoft IME 風)、atok(ATOK 風)、macos(macOS 風)
    "keymap_preset": "google",
    # 入力中・変換中の Ctrl キー操作(Ctrl+U/I/O/P/T で F6〜F10、Ctrl+H/D/B/F/A/E/N/M 等)を有効にするか
    "ctrl_shortcuts": True,
    # ---- 1.5.0: 句読点・記号・文字幅
    "punct_mode": "ten_maru",      # ten_maru(、。) / comma_period(，．) / ten_period(、．) / comma_maru(，。)
    "slash_mode": "nakaguro",      # nakaguro(・) / slash(／ または /)
    "bracket_mode": "kagi",        # kagi(「」) / square(［］ または [])
    "wave_mode": "tilde",          # tilde(～ U+FF5E) / wave(〜 U+301C)
    "alpha_width": "auto",         # auto(小文字全角・大文字半角) / half(半角) / full(全角)
    "digit_width": "half",         # half(半角) / full(全角)
    "symbol_width": "full",        # full(全角) / half(句読点・長音・括弧以外の記号を半角で入力)
    # ---- 1.5.0: 予測・学習・便利機能
    "suggest_enabled": False,      # 入力中にユーザー辞書・学習語の予測候補(サジェスト)を出し Tab で補完する
    "secret_mode": False,          # シークレットモード(学習履歴・自動登録語を出さず、新しい学習も一時停止)
    "calc_enabled": True,          # 数式(120*1.1= など)の計算結果を候補に出す
    "per_app_mode": False,         # アプリ・入力欄ごとに日本語/英字のオン・オフ状態を覚える
}

SPACE_MODES = (("auto", "自動"), ("full", "全角"), ("half", "半角"))
CTRL_SPACE_MODES = (("auto", "自動（US配列）"), ("on", "オン"), ("off", "オフ"))
HENKAN_MODES = (("standard", "標準（再変換）"), ("mac", "無変換=英字 / 変換=かな"))
ALT_TAP_MODES = (("off", "オフ"), ("alt", "左Alt=英字 / 右Alt=かな"))
KEYMAP_PRESETS = (("google", "Google風"), ("msime", "MS-IME風"), ("atok", "ATOK風"), ("macos", "Mac風"))
PUNCT_MODES = (("ten_maru", "、。"), ("comma_period", "，．"), ("ten_period", "、．"), ("comma_maru", "，。"))
SLASH_MODES = (("nakaguro", "・"), ("slash", "／"))
BRACKET_MODES = (("kagi", "「」"), ("square", "［］"))
WAVE_MODES = (("tilde", "～ (FF5E)"), ("wave", "〜 (301C)"))
ALPHA_WIDTHS = (("auto", "自動"), ("half", "半角"), ("full", "全角"))
DIGIT_WIDTHS = (("half", "半角"), ("full", "全角"))
SYMBOL_WIDTHS = (("full", "全角"), ("half", "半角"))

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

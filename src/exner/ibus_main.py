#!/usr/bin/env python3
"""Linux IBus 用の Exner IME エンジン。

Wayland / X11 の両方で候補ウィンドウが正しいカーソル位置に出るよう、IBus 標準の LookupTable と Preedit を使う。
Engine の変換スレッド完了通知(push)は GLib.idle_add でメインループに戻して画面を更新する。
"""
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time

import gi
gi.require_version("IBus", "1.0")
from gi.repository import GLib, IBus  # noqa: E402

from exner import APP_NAME, __version__  # noqa: E402
from exner.config import (  # noqa: E402
    CANDIDATE_SIZES,
    KEYMAP_PRESETS,
    LOCAL,
    PUNCT_MODES,
    SPACE_MODES,
    candidate_zoom,
    setup_logging,
)
from exner.kana_input import EVDEV_TO_VK  # noqa: E402

# Engine と同じ値(tests/test_ibus_engine.py で一致を確かめる)。
# 変換部(MeCab・onnxruntime など)を読み込まずに済むよう、ここに写しておく。
# Linux の配布版では、この IBus の窓口はシステムの Python(python3-gi)で動き、
# 変換はパッケージに同梱した Python の常駐プロセス(exner.posix_ipc)が受け持つ。
VK_BACK, VK_TAB, VK_RETURN, VK_ESCAPE, VK_SPACE = 0x08, 0x09, 0x0D, 0x1B, 0x20
VK_PRIOR, VK_NEXT, VK_END, VK_HOME = 0x21, 0x22, 0x23, 0x24
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28
VK_DELETE = 0x2E
VK_F6, VK_F7, VK_F8, VK_F9, VK_F10 = 0x75, 0x76, 0x77, 0x78, 0x79
VK_CAPITAL = 0x14
VK_KANA, VK_CONVERT, VK_NONCONVERT = 0x15, 0x1C, 0x1D
VK_LALT, VK_RALT = 0xA4, 0xA5
VK_DBE_ALPHANUMERIC, VK_DBE_KATAKANA, VK_DBE_HIRAGANA = 0xF0, 0xF1, 0xF2
VK_OEM_3 = 0xC0
SHIFT, CTRL, ALT, WIN, CAPS = 1, 2, 4, 8, 16
PAGE_SIZE = 9
SOCKET_PATH = os.environ.get("EXNER_SOCKET") or os.path.join(LOCAL, "exner.sock")
POLL_MS = 35          # 変換待ちのあいだ常駐プロセスに様子を聞く間隔
POLL_MAX = 60         # 聞く回数の上限(約 2 秒)
PANEL_SCHEMA = "org.freedesktop.ibus.panel"
PANEL_SAVED = os.path.join(LOCAL, "ibus-panel-font.json")  # 大きさを変える前の IBus の文字の設定(標準に戻すときに使う)


def escape(s):
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def unescape(s):
    out, i = [], 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            out.append({"t": "\t", "n": "\n", "r": "\r"}.get(s[i + 1], s[i + 1]))
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


log = logging.getLogger(__name__)

# IBus keyval → Engine の仮想キーコード(VK_*)
_KEYVAL_TO_VK = {
    IBus.KEY_BackSpace: VK_BACK,
    IBus.KEY_Tab: VK_TAB,
    IBus.KEY_ISO_Left_Tab: VK_TAB,
    IBus.KEY_Return: VK_RETURN,
    IBus.KEY_KP_Enter: VK_RETURN,
    IBus.KEY_Escape: VK_ESCAPE,
    IBus.KEY_space: VK_SPACE,
    IBus.KEY_Page_Up: VK_PRIOR,
    IBus.KEY_Page_Down: VK_NEXT,
    IBus.KEY_End: VK_END,
    IBus.KEY_Home: VK_HOME,
    IBus.KEY_Left: VK_LEFT,
    IBus.KEY_Up: VK_UP,
    IBus.KEY_Right: VK_RIGHT,
    IBus.KEY_Down: VK_DOWN,
    IBus.KEY_F6: VK_F6,
    IBus.KEY_F7: VK_F7,
    IBus.KEY_F8: VK_F8,
    IBus.KEY_F9: VK_F9,
    IBus.KEY_F10: VK_F10,
    IBus.KEY_Zenkaku_Hankaku: 0xF3,
    IBus.KEY_Henkan_Mode: VK_CONVERT,
    IBus.KEY_Muhenkan: VK_NONCONVERT,
    IBus.KEY_Hiragana_Katakana: VK_DBE_HIRAGANA,
    IBus.KEY_Katakana: VK_DBE_KATAKANA,
    IBus.KEY_Eisu_toggle: VK_DBE_ALPHANUMERIC,
    IBus.KEY_Caps_Lock: VK_CAPITAL,
    IBus.KEY_Delete: VK_DELETE,
    IBus.KEY_Shift_L: 0x10,  # Shift のタップ(英字の語の終わり)を見るため。アプリには渡す
    IBus.KEY_Shift_R: 0x10,
    IBus.KEY_Alt_L: VK_LALT,
    IBus.KEY_Alt_R: VK_RALT,
}
for _opt_name, _opt_vk in (("KEY_Henkan", VK_CONVERT), ("KEY_Romaji", VK_DBE_HIRAGANA), ("KEY_Kanji", 0x19)):
    _opt_kv = getattr(IBus, _opt_name, None)
    if _opt_kv is not None:
        _KEYVAL_TO_VK[_opt_kv] = _opt_vk


# テンキー(NumLock がオンのとき) → 仮想キー
_KEYPAD_TO_VK = {getattr(IBus, f"KEY_KP_{i}"): 0x60 + i for i in range(10)}
_KEYPAD_TO_VK.update({
    IBus.KEY_KP_Multiply: 0x6A, IBus.KEY_KP_Add: 0x6B, IBus.KEY_KP_Separator: 0x6C, IBus.KEY_KP_Subtract: 0x6D,
    IBus.KEY_KP_Decimal: 0x6E, IBus.KEY_KP_Divide: 0x6F, IBus.KEY_KP_Equal: 0x92,
})


def _map_key(keyval, state):
    """IBus の (keyval, state) を Engine 用の (vk, mods, ch) に変換する。"""
    mods = 0
    if state & IBus.ModifierType.SHIFT_MASK:
        mods |= SHIFT
    if state & IBus.ModifierType.CONTROL_MASK:
        mods |= CTRL
    if state & IBus.ModifierType.MOD1_MASK:
        mods |= ALT
    if state & IBus.ModifierType.SUPER_MASK:
        mods |= WIN
    if state & IBus.ModifierType.LOCK_MASK:
        mods |= CAPS

    # US 配列の Alt+` は VK_OEM_3 + ALT として Engine へ渡す
    if keyval in (IBus.KEY_grave, IBus.KEY_asciitilde) and (mods & ALT) and not (mods & (CTRL | WIN)):
        return VK_OEM_3, mods, ""

    if keyval in _KEYVAL_TO_VK:
        return _KEYVAL_TO_VK[keyval], mods, ""

    if keyval in _KEYPAD_TO_VK:  # テンキー: 入力中でなければアプリに渡し、入力中は半角のまま足す(engine)
        return _KEYPAD_TO_VK[keyval], mods, ""

    raw = IBus.keyval_to_unicode(keyval)
    cp = ord(raw) if isinstance(raw, str) and len(raw) == 1 else (raw if isinstance(raw, int) else 0)
    if cp == 0xA5:  # JIS キーボードの ¥ キー
        return 0xBA, mods, "\\"
    ch = chr(cp) if 0x20 < cp <= 0x7E else ""
    if "a" <= ch <= "z" or "A" <= ch <= "Z":
        return ord(ch.upper()), mods, ch
    if "0" <= ch <= "9":
        return ord(ch), mods, ch
    if ch:
        return 0xBA, mods, ch  # 記号キー: Engine へ実文字 ch をそのまま渡す
    return 0, mods, ""


class LocalCore:
    """同じプロセスの中で変換する(開発・テスト用)。変換部をここで初めて読み込む。"""

    _shared = None

    def __init__(self, push):
        from exner import exner_lm, local_lm
        from exner.config import Settings
        from exner.converter import Converter
        from exner.engine import Engine

        cls = type(self)
        if cls._shared is None:
            settings = Settings()
            cls._shared = (settings, Converter())

            def load():
                if not exner_lm.load(settings["lm_device"], settings["lm_release_minutes"]):
                    local_lm.load()
            threading.Thread(target=load, daemon=True, name="models").start()
        self.settings, converter = cls._shared
        self.engine = Engine(converter, self.settings, on_change=lambda what: None, push=push)
        self.polls = False  # 変換の終わりは push で知らされる

    @property
    def waiting(self):
        return self.engine.waiting

    def _reset_if_idle(self):
        with self.engine.lock:
            if not self.engine.composing():
                self.engine.reset()

    def request(self, client, line):
        if line == "VIEW":
            return json.dumps(self.engine.view(), ensure_ascii=False)
        if line == "INFO":
            return json.dumps({
                "ai_enabled": bool(self.settings["ai_enabled"]),
                "live_conversion": bool(self.settings["live_conversion"]),
                "kana_input": bool(self.settings["kana_input"]),
                "secret_mode": bool(self.settings["secret_mode"]),
                "suggest_enabled": bool(self.settings["suggest_enabled"]),
                "candidate_size": self.settings["candidate_size"],
                "space_mode": self.settings["space_mode"],
                "punct_mode": self.settings["punct_mode"],
                "keymap_preset": self.settings["keymap_preset"],
            })
        if line.startswith("SET_OPT\t"):
            parts = line.split("\t", 2)
            if len(parts) == 3:
                k, v = parts[1], parts[2]
                if isinstance(self.settings[k], bool):
                    self.settings[k] = v in ("1", "true", "True")
                else:
                    self.settings[k] = v
                self._reset_if_idle()
                return "OK"
            return "NG"
        if line.startswith("SET_SPACE\t"):
            self.settings["space_mode"] = line.split("\t", 1)[1]
            return "OK"
        if line.startswith("SET_CAND_SIZE\t"):
            self.settings["candidate_size"] = line.split("\t", 1)[1]
            return "OK"
        if line in ("SET_AI\t1", "SET_AI\t0"):
            self.settings["ai_enabled"] = line.endswith("1")
            return "OK"
        if line in ("SET_LIVE\t1", "SET_LIVE\t0"):
            self.settings["live_conversion"] = line.endswith("1")
            return "OK"
        if line in ("SET_KANA\t1", "SET_KANA\t0"):
            self.settings["kana_input"] = line.endswith("1")
            return "OK"
        if line == "PENDING":
            return "0"
        if line.startswith("UPDATE_"):  # 更新は常駐プロセスの仕事。同じプロセスで動かすとき(テスト)は無い
            return "{}"
        return self.engine.handle(client, line)


class DaemonCore:
    """常駐プロセス(exner.posix_ipc)に UNIX ソケットで頼む。macOS の ExnerIMK.swift と同じやり方。

    つながらなければ launcher で常駐プロセスを起こし、少し待ってつなぎ直す。
    """

    def __init__(self, launcher, path=SOCKET_PATH):
        self.launcher = launcher
        self.path = path
        self.sock = None
        self.lock = threading.Lock()
        self.polls = True  # 変換の終わりは PENDING を聞いて知る

    def _connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5.0)
        try:
            s.connect(self.path)
        except OSError:
            s.close()
            return None
        return s

    def _ensure(self):
        if self.sock is not None:
            return self.sock
        s = self._connect()
        if s is None and self.launcher and os.access(self.launcher, os.X_OK):
            log.info("starting daemon: %s", self.launcher)
            subprocess.Popen([self.launcher], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
            deadline = time.monotonic() + 8.0  # 初回は辞書の読み込みで数秒かかる
            while s is None and time.monotonic() < deadline:
                time.sleep(0.1)
                s = self._connect()
        self.sock = s
        return s

    def _drop(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _send(self, client, line):
        s = self._ensure()
        if s is None:
            return None
        s.sendall(f"CLIENT\t{client}\n{line}\n".encode("utf-8"))
        buf = b""
        while buf.count(b"\n") < 2:
            chunk = s.recv(65536)
            if not chunk:
                raise OSError("closed")
            buf += chunk
        return buf.decode("utf-8").split("\n")[1]

    def request(self, client, line):
        with self.lock:
            for _ in range(2):  # 常駐プロセスが入れ替わったときは 1 回だけつなぎ直す
                try:
                    reply = self._send(client, line)
                    if reply is None:
                        return None
                    return reply
                except OSError:
                    self._drop()
            return None


FEEDBACK_URL = "https://exner.jp/feedback"


def feedback_url():
    """ご意見のページの URL。付けるのは版と OS だけ (入力した内容は付けない)。"""
    return f"{FEEDBACK_URL}?v={__version__}&os=linux"


def split_font(desc):
    """Pango の書体の指定("Noto Sans CJK JP Bold 11")を (名前, 大きさ) に分ける。大きさが無ければ 11。"""
    name, _, size = desc.strip().rpartition(" ")
    try:
        return name or "Sans", float(size)
    except ValueError:
        return desc.strip() or "Sans", 11.0


def apply_panel_font(zoom, saved_path=PANEL_SAVED):
    """IBus の候補の窓の文字を zoom 倍にする。Linux の候補の窓は IBus のパネルが描くので、Exner からは
    パネルの「独自のフォント」(org.freedesktop.ibus.panel の use-custom-font・custom-font、ibus-setup の
    「カスタムフォントを使う」と同じ)を書き換えるしかない。これは IBus 全体の設定なので、変える前の値を
    saved_path に取っておき、標準(1.0)に戻したら元に戻す。GNOME Shell の候補の窓はこの設定を読まない
    (GNOME の方針。大きくするには GNOME の「大きな文字」)。設定を書けたら True。"""
    try:
        from gi.repository import Gio
    except ImportError:
        return False
    src = Gio.SettingsSchemaSource.get_default()
    if src is None or src.lookup(PANEL_SCHEMA, True) is None:
        return False
    gs = Gio.Settings.new(PANEL_SCHEMA)
    try:
        with open(saved_path, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = None
    if abs(zoom - 1.0) < 1e-6:
        if saved:
            gs.set_boolean("use-custom-font", bool(saved.get("use")))
            gs.set_string("custom-font", str(saved.get("font") or "Sans 10"))
            Gio.Settings.sync()
            try:
                os.remove(saved_path)
            except OSError:
                pass
        return True
    if not saved:
        saved = {"use": gs.get_boolean("use-custom-font"), "font": gs.get_string("custom-font")}
        os.makedirs(os.path.dirname(saved_path), exist_ok=True)
        with open(saved_path, "w", encoding="utf-8") as f:
            json.dump(saved, f, ensure_ascii=False)
    base = saved["font"] if saved.get("use") else system_font() or saved["font"]
    name, size = split_font(base)
    gs.set_string("custom-font", f"{name} {round(size * zoom, 1):g}")
    gs.set_boolean("use-custom-font", True)
    Gio.Settings.sync()
    return True


def system_font():
    """デスクトップの文字の書体(GNOME 系の org.gnome.desktop.interface font-name)。わからなければ None。"""
    try:
        from gi.repository import Gio
        src = Gio.SettingsSchemaSource.get_default()
        if src is not None and src.lookup("org.gnome.desktop.interface", True) is not None:
            return Gio.Settings.new("org.gnome.desktop.interface").get_string("font-name") or None
    except Exception:  # noqa: BLE001 — 書体が分からないだけなので、IBus の設定の値を使う
        pass
    return None


def update_label(st):
    """入力メニューの更新の項目の文。状態の一言があれば後ろに添える。"""
    if st.get("version"):
        label = f"{APP_NAME} {st['version']} に更新する…"
    else:
        label = "新しいバージョンを確かめる"
    return f"{label}（{st['state']}）" if st.get("state") else label


def open_feedback():
    """既定のブラウザーで開くだけ。IME 自身は通信しない。"""
    try:
        subprocess.Popen(["xdg-open", feedback_url()], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        logging.exception("feedback page")


def open_dictionary(daemon_launcher=None):
    """ユーザー辞書の窓(exner.dict_window、GTK 3)を別のプロセスで開く。配布版は常駐プロセスを起こすスクリプトの
    隣の exner-dict、無ければ(開発用の導入)この Python で。"""
    side = os.path.join(os.path.dirname(daemon_launcher), "exner-dict") if daemon_launcher else ""
    cmd = [side] if side and os.access(side, os.X_OK) else [sys.executable, "-m", "exner.dict_window"]
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        logging.exception("dictionary window")


class ExnerIBusEngine(IBus.Engine):
    __gtype_name__ = "ExnerIBusEngine"
    daemon_launcher = None  # main() で --daemon が渡されたら、常駐プロセスに頼む

    def __init__(self):
        super().__init__()
        self.client_id = f"ibus:{os.getpid()}:{id(self)}"
        cls = type(self)
        if cls.daemon_launcher:
            self.core = DaemonCore(cls.daemon_launcher)
        else:
            self.core = LocalCore(push=self._on_async_push)
        self._poll_gen = 0
        self.password = False  # いまの入力欄がパスワードや暗証番号の欄か
        self.lookup = IBus.LookupTable.new(PAGE_SIZE, 0, True, True)
        self.props = IBus.PropList()
        self._init_props()

    # ---- 常駐プロセスとのやりとり
    def _ask(self, line, default=""):
        reply = self.core.request(self.client_id, line)
        return default if reply is None else reply

    def _info(self):
        try:
            return json.loads(self._ask("INFO", "{}"))
        except ValueError:
            return {}

    def _view(self):
        try:
            return json.loads(self._ask("VIEW", "null"))
        except ValueError:
            return None

    def _make_radio_menu(self, prefix, title, desc, options, chosen):
        plist = IBus.PropList()
        mapping = {}
        for key, name in options:
            p = IBus.Property.new(
                f"{prefix}.{key}", IBus.PropType.RADIO,
                IBus.Text.new_from_string(name), None, IBus.Text.new_from_string(name), True, True,
                IBus.PropState.CHECKED if key == chosen else IBus.PropState.UNCHECKED, None,
            )
            mapping[key] = p
            plist.append(p)
        menu = IBus.Property.new(
            prefix, IBus.PropType.MENU,
            IBus.Text.new_from_string(title), None, IBus.Text.new_from_string(desc),
            True, True, IBus.PropState.UNCHECKED, plist,
        )
        return menu, mapping

    # ---- 入力メニューの項目
    def _init_props(self):
        info = self._info()
        self.prop_ai = IBus.Property.new(
            "exner.ai", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("AI 変換 (F9)"), None,
            IBus.Text.new_from_string("文脈を使った AI 変換のオン/オフ"),
            True, True,
            IBus.PropState.CHECKED if info.get("ai_enabled", True) else IBus.PropState.UNCHECKED, None,
        )
        self.prop_live = IBus.Property.new(
            "exner.live", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("ライブ変換"), None,
            IBus.Text.new_from_string("入力と同時に自動変換するモード"),
            True, True,
            IBus.PropState.CHECKED if info.get("live_conversion") else IBus.PropState.UNCHECKED, None,
        )
        self.prop_suggest = IBus.Property.new(
            "exner.suggest", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("予測候補（Tab で補完）"), None,
            IBus.Text.new_from_string("入力中にユーザー辞書や覚えた変換から補完候補を出します"),
            True, True,
            IBus.PropState.CHECKED if info.get("suggest_enabled") else IBus.PropState.UNCHECKED, None,
        )
        self.prop_kana = IBus.Property.new(
            "exner.kana", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("かな入力"), None,
            IBus.Text.new_from_string("キーボードのかなの刻印どおりに打つ（JIS 配列）。オフならローマ字入力"),
            True, True,
            IBus.PropState.CHECKED if info.get("kana_input") else IBus.PropState.UNCHECKED, None,
        )
        self.prop_secret = IBus.Property.new(
            "exner.secret", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("シークレットモード（学習停止）"), None,
            IBus.Text.new_from_string("学習履歴を出さず、新しい学習や自動登録も一時停止します"),
            True, True,
            IBus.PropState.CHECKED if info.get("secret_mode") else IBus.PropState.UNCHECKED, None,
        )
        self.prop_size, self.prop_sizes = self._make_radio_menu(
            "exner.size", "候補ウィンドウの大きさ",
            "IBus の候補の窓の文字の大きさ(GNOME では変わりません)",
            [(k, name) for k, name, _ in CANDIDATE_SIZES],
            info.get("candidate_size", "medium"),
        )
        self.prop_space, self.prop_spaces = self._make_radio_menu(
            "exner.space", "スペースの幅",
            "文字を入力していないときの Space。Shift を押すと逆の幅",
            SPACE_MODES, info.get("space_mode", "auto"),
        )
        self.prop_punct, self.prop_puncts = self._make_radio_menu(
            "exner.punct", "句読点",
            "ローマ字入力の句読点（、。 / ，． / 、． / ，。）",
            PUNCT_MODES, info.get("punct_mode", "ten_maru"),
        )
        self.prop_keymap, self.prop_keymaps = self._make_radio_menu(
            "exner.keymap", "キー設定",
            "入力中・変換中のキー操作プリセット",
            KEYMAP_PRESETS, info.get("keymap_preset", "google"),
        )
        self.prop_dict = IBus.Property.new(
            "exner.dict", IBus.PropType.NORMAL,
            IBus.Text.new_from_string("ユーザー辞書…"), None,
            IBus.Text.new_from_string("登録した語の一覧・追加・削除、ほかの IME の辞書の読み込み"),
            True, True, IBus.PropState.UNCHECKED, None,
        )
        self.prop_feedback = IBus.Property.new(
            "exner.feedback", IBus.PropType.NORMAL,
            IBus.Text.new_from_string("ご意見・不具合の報告…"), None,
            IBus.Text.new_from_string("ブラウザーで報告のページを開きます"),
            True, True, IBus.PropState.UNCHECKED, None,
        )
        st = self._update_status()
        self.prop_update = IBus.Property.new(
            "exner.update", IBus.PropType.NORMAL,
            IBus.Text.new_from_string(update_label(st)), None,
            IBus.Text.new_from_string("exner.jp に新しいバージョンがあるかを確かめます"),
            True, True, IBus.PropState.UNCHECKED, None,
        )
        self.prop_update_auto = IBus.Property.new(
            "exner.update_auto", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("更新を自動で確かめる"), None,
            IBus.Text.new_from_string("1 日に 1 回くらい、新しいバージョンがあるかを確かめます"),
            True, True,
            IBus.PropState.CHECKED if st.get("auto", True) else IBus.PropState.UNCHECKED, None,
        )
        for p in (self.prop_ai, self.prop_live, self.prop_suggest, self.prop_kana, self.prop_secret,
                  self.prop_space, self.prop_punct, self.prop_keymap, self.prop_size,
                  self.prop_dict, self.prop_feedback, self.prop_update, self.prop_update_auto):
            self.props.append(p)

    def _update_status(self, line="UPDATE_STATUS"):
        """常駐プロセスの更新の状態 {"auto","state","busy","version"}。つながらなければ空。"""
        try:
            st = json.loads(self._ask(line, "{}"))
        except ValueError:
            return {}
        return st if isinstance(st, dict) else {}

    def _refresh_update(self, st=None):
        st = self._update_status() if st is None else st
        self.prop_update.set_label(IBus.Text.new_from_string(update_label(st)))
        self.prop_update.set_sensitive(not st.get("busy"))
        self.prop_update_auto.set_state(
            IBus.PropState.CHECKED if st.get("auto", True) else IBus.PropState.UNCHECKED)
        self.update_property(self.prop_update)
        self.update_property(self.prop_update_auto)
        return st

    def _watch_update(self, left=120):
        """確かめている・取ってきている間、メニューの一言を 1 秒ごとに新しくする。"""
        def step():
            nonlocal left
            left -= 1
            return bool(self._refresh_update().get("busy")) and left > 0
        GLib.timeout_add(1000, step)

    def _refresh_props(self):
        info = self._info()
        for prop, key, default in (
            (self.prop_ai, "ai_enabled", True),
            (self.prop_live, "live_conversion", False),
            (self.prop_suggest, "suggest_enabled", False),
            (self.prop_kana, "kana_input", False),
            (self.prop_secret, "secret_mode", False),
        ):
            prop.set_state(IBus.PropState.CHECKED if info.get(key, default) else IBus.PropState.UNCHECKED)
            self.update_property(prop)
        self._refresh_radio(self.prop_sizes, info.get("candidate_size", "medium"))
        self._refresh_radio(self.prop_spaces, info.get("space_mode", "auto"))
        self._refresh_radio(self.prop_puncts, info.get("punct_mode", "ten_maru"))
        self._refresh_radio(self.prop_keymaps, info.get("keymap_preset", "google"))
        self._refresh_update()

    def _refresh_radio(self, props, chosen):
        for key, p in props.items():
            p.set_state(IBus.PropState.CHECKED if key == chosen else IBus.PropState.UNCHECKED)
            self.update_property(p)

    def do_enable(self):
        self.register_properties(self.props)
        self.get_surrounding_text()

    def do_focus_in(self):
        self.register_properties(self.props)
        self._refresh_props()
        self.get_surrounding_text()
        self._sync_ui("")

    def do_property_activate(self, prop_name, prop_state):
        on = "1" if prop_state == IBus.PropState.CHECKED else "0"
        if prop_name == "exner.ai":
            self._ask(f"SET_AI\t{on}")
        elif prop_name == "exner.live":
            self._ask(f"SET_LIVE\t{on}")
        elif prop_name == "exner.kana":
            self._ask(f"SET_KANA\t{on}")
        elif prop_name == "exner.suggest":
            self._ask(f"SET_OPT\tsuggest_enabled\t{on}")
        elif prop_name == "exner.secret":
            self._ask(f"SET_OPT\tsecret_mode\t{on}")
        elif prop_name.startswith("exner.size."):
            key = prop_name[len("exner.size."):]
            if prop_state != IBus.PropState.CHECKED:
                return  # ラジオは外れた項目にも知らせが来る。選ばれた項目だけを見る
            self._ask(f"SET_CAND_SIZE\t{key}")
            try:
                apply_panel_font(candidate_zoom(key))
            except Exception:  # noqa: BLE001 — 文字の大きさが変わらないだけで、入力は続けられる
                log.exception("panel font")
            self._refresh_radio(self.prop_sizes, key)
            return
        elif prop_name.startswith("exner.space."):
            if prop_state == IBus.PropState.CHECKED:
                key = prop_name[len("exner.space."):]
                self._ask(f"SET_SPACE\t{key}")
                self._refresh_radio(self.prop_spaces, key)
            return
        elif prop_name.startswith("exner.punct."):
            if prop_state == IBus.PropState.CHECKED:
                key = prop_name[len("exner.punct."):]
                self._ask(f"SET_OPT\tpunct_mode\t{key}")
                self._refresh_radio(self.prop_puncts, key)
            return
        elif prop_name.startswith("exner.keymap."):
            if prop_state == IBus.PropState.CHECKED:
                key = prop_name[len("exner.keymap."):]
                self._ask(f"SET_OPT\tkeymap_preset\t{key}")
                self._refresh_radio(self.prop_keymaps, key)
            return
        elif prop_name == "exner.dict":
            open_dictionary(self.daemon_launcher)
            return
        elif prop_name == "exner.feedback":
            open_feedback()
            return
        elif prop_name == "exner.update":
            # 新しい版が分かっていれば取ってきて開く。まだなら確かめる
            have = self._update_status().get("version")
            self._refresh_update(self._update_status("UPDATE_INSTALL" if have else "UPDATE_CHECK"))
            self._watch_update()
            return
        elif prop_name == "exner.update_auto":
            self._refresh_update(self._update_status(f"UPDATE_AUTO\t{on}"))
            return
        self._refresh_props()

    def do_set_content_type(self, purpose, hints):
        """入力欄の種類。パスワードや暗証番号の欄ではキーに手を出さない(変換せず、覚えもしない)。"""
        was, self.password = self.password, int(purpose) in (int(IBus.InputPurpose.PASSWORD), int(IBus.InputPurpose.PIN))
        if self.password and not was:
            self.do_reset()

    def do_focus_out(self):
        self._poll_gen += 1
        self._ask("FOCUS")
        self.hide_preedit_text()
        self.hide_lookup_table()

    def do_reset(self):
        self._poll_gen += 1
        self._ask("ENDED")
        self.hide_preedit_text()
        self.hide_lookup_table()

    def do_candidate_clicked(self, index, button, state):
        if self._ask(f"CLICK_CAND\t{int(index)}") == "1":
            self._pull_async_state()

    def do_page_up(self):
        if self._ask("PAGE\t-1") == "1":
            self._pull_async_state()

    def do_page_down(self):
        if self._ask("PAGE\t1") == "1":
            self._pull_async_state()

    def _surrounding_selection_and_context(self):
        try:
            text_obj, cursor_pos, anchor_pos = self.get_surrounding_text()
            if text_obj:
                s = text_obj.get_text()
                if s:
                    lo, hi = min(cursor_pos, anchor_pos), max(cursor_pos, anchor_pos)
                    sel = s[lo:hi] if hi > lo else ""
                    return sel, s[:lo][-200:], cursor_pos, lo, hi
        except Exception:
            pass
        return "", "", 0, 0, 0

    def _surrounding_context(self):
        return self._surrounding_selection_and_context()[1]

    # ---- キー
    def do_process_key_event(self, keyval, keycode, state):
        if self.password:
            return False
        if state & IBus.ModifierType.RELEASE_MASK:
            if keyval in (IBus.KEY_Alt_L, IBus.KEY_Alt_R):
                vk_up = VK_LALT if keyval == IBus.KEY_Alt_L else VK_RALT
                self.core.request(self.client_id, f"MOD_UP\t{vk_up}")
            return False
        vk, mods, ch = _map_key(keyval, state)
        if vk in (VK_LALT, VK_RALT):
            self.core.request(self.client_id, f"TEST\t{vk}\t{mods}")
            return False
        # キーの場所(JIS 配列の VK)。かな入力はこれで決める(Shift+0 のように文字にならないキーもある)
        pos = EVDEV_TO_VK.get(keycode) if vk not in _KEYVAL_TO_VK.values() else None
        if vk == 0 and not ch:
            if pos is None:
                return False
            vk = pos
        if vk == VK_F7 and mods == CTRL:
            if self._ask("MODE", "0") == "1":
                open_dictionary(self.daemon_launcher)
                return True
            return False
        if vk == VK_CONVERT and not (mods & (CTRL | ALT | WIN)):
            sel, before, cur, lo, hi = self._surrounding_selection_and_context()
            if sel and len(sel) <= 64 and self._view() is None:
                resp = self.core.request(self.client_id, f"RECONVERT\t{escape(sel)}\t{escape(before)}")
                if resp and resp.startswith("1\t"):
                    try:
                        self.delete_surrounding_text(lo - cur, hi - lo)
                    except Exception:
                        pass
                    eat = self._apply(resp)
                    if self.core.polls:
                        self._start_poll()
                    return eat
        doc = escape(self._surrounding_context())
        resp = self.core.request(self.client_id, f"KEY_EX\t{vk}\t{mods}\t{doc}\t{escape(ch)}\t{pos or ''}")
        if resp is None:  # 常駐プロセスが動かない: キーはアプリにそのまま渡す
            return False
        if vk == 0x10:
            return False  # Shift は知らせるだけ(入力中の表示は変わらない)。アプリにも渡す
        eat = self._apply(resp)
        if self.core.polls:
            self._start_poll()
        return eat

    def _apply(self, resp):
        eat_s, commit_s, disp_s, caret_s, del_s = (resp.split("\t") + ["", "", "", "-1", "0"])[:5]
        commit = unescape(commit_s)
        disp = unescape(disp_s)
        del_back = int(del_s) if del_s.lstrip("-").isdigit() else 0
        caret = int(caret_s) if caret_s.lstrip("-").isdigit() else -1
        if del_back > 0:
            try:
                self.delete_surrounding_text(-del_back, del_back)
            except Exception:
                pass
        if commit:
            self.commit_text(IBus.Text.new_from_string(commit))
        self._sync_ui(disp, caret)
        return eat_s == "1"

    def _start_poll(self):
        """変換やライブ変換の結果が後から届くので、終わるまで少しずつ様子を聞く。

        キーの返事と結果の到着が行き違うことがあるので、待ちが無くても 1 回は取りに行く。
        """
        self._poll_gen += 1
        gen = self._poll_gen
        left = [POLL_MAX]

        def tick():
            if gen != self._poll_gen:
                return False
            left[0] -= 1
            pending = self._ask("PENDING", "0") == "1"
            if not pending or left[0] <= 0:
                self._pull_async_state()
                return False
            return True
        GLib.timeout_add(POLL_MS, tick)

    def _on_async_push(self, client):
        if client == self.client_id:
            GLib.idle_add(self._pull_async_state)

    def _pull_async_state(self):
        resp = self.core.request(self.client_id, "STATE_EX")
        if resp is not None:
            self._apply(resp)
        return False

    def _sync_ui(self, disp, caret=-1):
        if not disp:
            self.hide_preedit_text()
            self.hide_lookup_table()
            return
        view = self._view()

        ib_text = IBus.Text.new_from_string(disp)
        attrs = IBus.AttrList()
        if view and view["segs"]:
            pos = 0
            for seg_text, focused in view["segs"]:
                end = pos + len(seg_text)
                uline = IBus.AttrUnderline.DOUBLE if focused else IBus.AttrUnderline.SINGLE
                attrs.append(IBus.Attribute.new(IBus.AttrType.UNDERLINE, uline, pos, end))
                if focused:
                    attrs.append(IBus.Attribute.new(IBus.AttrType.BACKGROUND, 0xDCE8FC, pos, end))
                pos = end
        else:
            attrs.append(IBus.Attribute.new(IBus.AttrType.UNDERLINE, IBus.AttrUnderline.SINGLE, 0, len(disp)))
        ib_text.set_attributes(attrs)
        cursor_pos = caret if 0 <= caret <= len(disp) else len(disp)
        self.update_preedit_text_with_mode(ib_text, cursor_pos, True, IBus.PreeditFocusMode.COMMIT)

        if view and view["cands"]:
            self.lookup.clear()
            selected_in_page = 0
            for idx, (_, cand, selected, ai_pick, desc) in enumerate(view["cands"]):
                label = cand
                if ai_pick:
                    label += " •"
                if desc:
                    label += f"  ({desc})"
                self.lookup.append_candidate(IBus.Text.new_from_string(label))
                if selected:
                    selected_in_page = idx
            self.lookup.set_cursor_pos(selected_in_page)
            self.update_lookup_table(self.lookup, True)
        else:
            self.hide_lookup_table()


class IMApp:
    def __init__(self, exec_by_ibus):
        IBus.init()
        self.mainloop = GLib.MainLoop()
        self.bus = IBus.Bus()
        self.bus.connect("disconnected", lambda *_: self.mainloop.quit())
        self.factory = IBus.Factory.new(self.bus.get_connection())
        self.factory.add_engine("exner", ExnerIBusEngine.__gtype__)
        if exec_by_ibus:
            self.bus.request_name("jp.exner.IBus.ExnerIME", 0)
        else:
            comp = IBus.Component.new(
                "jp.exner.IBus.ExnerIME",
                f"{APP_NAME} Input Method",
                __version__,
                "MIT",
                "xoughn",
                "https://exner.jp",
                "",
                "exner-ime",
            )
            eng = IBus.EngineDesc.new(
                "exner",
                APP_NAME,
                "文脈で選ぶ日本語入力",
                "ja",
                "MIT",
                "xoughn",
                "",
                "default",
            )
            comp.add_engine(eng)
            self.bus.register_component(comp)

    def run(self):
        self.mainloop.run()


def main():
    setup_logging()
    args = sys.argv[1:]
    if "--daemon" in args:  # --daemon <常駐プロセスを起こすスクリプト>
        i = args.index("--daemon")
        ExnerIBusEngine.daemon_launcher = args[i + 1] if i + 1 < len(args) else None
    IMApp("--ibus" in args).run()


if __name__ == "__main__":
    main()

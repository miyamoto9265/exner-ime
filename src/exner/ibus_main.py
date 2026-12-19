#!/usr/bin/env python3
"""Linux IBus 用の Exner IME エンジン。

Wayland / X11 の両方で候補ウィンドウが正しいカーソル位置に出るよう、IBus 標準の LookupTable と Preedit を使う。
Engine の変換スレッド完了通知(push)は GLib.idle_add でメインループに戻して画面を更新する。
"""
import logging
import os
import sys

import gi
gi.require_version("IBus", "1.0")
from gi.repository import GLib, IBus  # noqa: E402

from exner import APP_NAME, exner_lm, local_lm  # noqa: E402
from exner.config import Settings, setup_logging  # noqa: E402
from exner.converter import Converter  # noqa: E402
from exner.engine import (  # noqa: E402
    ALT, CAPS, CTRL, PAGE_SIZE, SHIFT, WIN,
    VK_BACK, VK_DOWN, VK_ESCAPE, VK_F6, VK_F7, VK_F9,
    VK_LEFT, VK_OEM_3, VK_RETURN, VK_RIGHT, VK_SPACE, VK_TAB, VK_UP,
    Engine, escape, unescape,
)
from exner.history import History  # noqa: E402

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
    IBus.KEY_Left: VK_LEFT,
    IBus.KEY_Up: VK_UP,
    IBus.KEY_Right: VK_RIGHT,
    IBus.KEY_Down: VK_DOWN,
    IBus.KEY_F6: VK_F6,
    IBus.KEY_F7: VK_F7,
    IBus.KEY_F9: VK_F9,
    IBus.KEY_Zenkaku_Hankaku: 0xF3,
    IBus.KEY_Henkan_Mode: 0xF3,
    IBus.KEY_Muhenkan: 0xF3,
    IBus.KEY_Eisu_toggle: 0xF3,
    IBus.KEY_Delete: 0x2E,
}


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

    # Linux で一般的な Ctrl+Space や Alt+` もオン/オフ切り替えとして扱う
    if (keyval == IBus.KEY_space and (mods & CTRL)) or (keyval in (IBus.KEY_grave, IBus.KEY_asciitilde) and (mods & ALT)):
        return 0xF3, 0, ""

    if keyval in _KEYVAL_TO_VK:
        return _KEYVAL_TO_VK[keyval], mods, ""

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


class ExnerIBusEngine(IBus.Engine):
    __gtype_name__ = "ExnerIBusEngine"
    _shared_converter = None
    _shared_settings = None
    _shared_history = None
    _models_started = False

    def __init__(self):
        super().__init__()
        cls = type(self)
        if cls._shared_settings is None:
            cls._shared_settings = Settings()
            cls._shared_converter = Converter()
            cls._shared_history = History(enabled=lambda: bool(cls._shared_settings["history_enabled"]))
        if not cls._models_started:
            cls._models_started = True
            import threading
            threading.Thread(target=self._load_models, daemon=True, name="models").start()

        self.client_id = f"ibus:{id(self)}"
        self.core = Engine(
            cls._shared_converter,
            cls._shared_settings,
            on_change=lambda what: self._refresh_props() if what == "mode" else None,
            push=self._on_async_push,
            history=cls._shared_history,
        )
        self.lookup = IBus.LookupTable.new(PAGE_SIZE, 0, True, True)
        self.props = IBus.PropList()
        self._init_props()

    def _init_props(self):
        s = self._shared_settings
        self.prop_ai = IBus.Property.new(
            "exner.ai", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("AI 変換 (F9)"), None,
            IBus.Text.new_from_string("文脈を使った AI 変換のオン/オフ"),
            True, True,
            IBus.PropState.CHECKED if s["ai_enabled"] else IBus.PropState.UNCHECKED, None,
        )
        self.prop_live = IBus.Property.new(
            "exner.live", IBus.PropType.TOGGLE,
            IBus.Text.new_from_string("ライブ変換（試作）"), None,
            IBus.Text.new_from_string("入力と同時に自動変換するモード"),
            True, True,
            IBus.PropState.CHECKED if s["live_conversion"] else IBus.PropState.UNCHECKED, None,
        )
        self.props.append(self.prop_ai)
        self.props.append(self.prop_live)

    def _refresh_props(self):
        s = self._shared_settings
        self.prop_ai.set_state(IBus.PropState.CHECKED if s["ai_enabled"] else IBus.PropState.UNCHECKED)
        self.prop_live.set_state(IBus.PropState.CHECKED if s["live_conversion"] else IBus.PropState.UNCHECKED)
        self.update_property(self.prop_ai)
        self.update_property(self.prop_live)

    @staticmethod
    def _load_models():
        if not exner_lm.load(ExnerIBusEngine._shared_settings["lm_device"]):
            local_lm.load()

    def do_enable(self):
        self.set_capabilities(IBus.Capabilite.PREEDIT_TEXT | IBus.Capabilite.LOOKUP_TABLE | IBus.Capabilite.SURROUNDING_TEXT)
        self.register_properties(self.props)
        self.get_surrounding_text()

    def do_focus_in(self):
        self.register_properties(self.props)
        self._refresh_props()
        self.get_surrounding_text()
        self._sync_ui("")

    def do_property_activate(self, prop_name, prop_state):
        s = self._shared_settings
        checked = (prop_state == IBus.PropState.CHECKED)
        if prop_name == "exner.ai":
            s["ai_enabled"] = checked
            self._refresh_props()
        elif prop_name == "exner.live":
            s["live_conversion"] = checked
            self._refresh_props()

    def do_focus_out(self):
        self.core.handle(self.client_id, "FOCUS")
        self.hide_preedit_text()
        self.hide_lookup_table()

    def do_reset(self):
        self.core.handle(self.client_id, "ENDED")
        self.hide_preedit_text()
        self.hide_lookup_table()

    def _surrounding_context(self):
        try:
            text_obj, cursor_pos, _ = self.get_surrounding_text()
            if text_obj:
                s = text_obj.get_text()
                if s:
                    return s[:cursor_pos][-200:]
        except Exception:
            pass
        return ""

    def do_process_key_event(self, keyval, keycode, state):
        if state & IBus.ModifierType.RELEASE_MASK:
            return False
        vk, mods, ch = _map_key(keyval, state)
        if vk == 0 and not ch:
            return False
        doc = escape(self._surrounding_context())
        resp = self.core.handle(self.client_id, f"KEY\t{vk}\t{mods}\t{doc}\t{escape(ch)}")
        eat_s, commit_s, disp_s = (resp.split("\t") + ["", "", ""])[:3]
        commit = unescape(commit_s)
        disp = unescape(disp_s)
        if commit:
            self.commit_text(IBus.Text.new_from_string(commit))
        self._sync_ui(disp)
        return eat_s == "1"

    def _on_async_push(self, client):
        if client == self.client_id:
            GLib.idle_add(self._pull_async_state)

    def _pull_async_state(self):
        resp = self.core.handle(self.client_id, "STATE")
        _, commit_s, disp_s = (resp.split("\t") + ["", "", ""])[:3]
        commit = unescape(commit_s)
        disp = unescape(disp_s)
        if commit:
            self.commit_text(IBus.Text.new_from_string(commit))
        self._sync_ui(disp)
        return False

    def _sync_ui(self, disp):
        view = self.core.view()
        if not disp:
            self.hide_preedit_text()
            self.hide_lookup_table()
            return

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
        self.update_preedit_text_with_mode(ib_text, len(disp), True, IBus.PreeditFocusMode.COMMIT)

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
        self.factory.add_engine("exner", GLib.Type.from_name("ExnerIBusEngine"))
        if exec_by_ibus:
            self.bus.request_name("jp.exner.IBus.ExnerIME", 0)
        else:
            comp = IBus.Component.new(
                "jp.exner.IBus.ExnerIME",
                f"{APP_NAME} Input Method",
                "1.0.0",
                "MIT",
                "mymt",
                "https://github.com/miyamoto9265/exner-ime",
                "",
                "exner-ime",
            )
            eng = IBus.EngineDesc.new(
                "exner",
                APP_NAME,
                "文脈で選ぶ日本語入力",
                "ja",
                "MIT",
                "mymt",
                "",
                "default",
            )
            comp.add_engine(eng)
            self.bus.register_component(comp)

    def run(self):
        self.mainloop.run()


def main():
    setup_logging()
    _ = ExnerIBusEngine  # GType 登録を確定させる
    IMApp("--ibus" in sys.argv).run()


if __name__ == "__main__":
    main()

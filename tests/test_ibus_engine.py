import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"))

try:
    import gi
    gi.require_version("IBus", "1.0")
    from gi.repository import GLib, IBus
    HAS_IBUS = True
except Exception:
    HAS_IBUS = False


def _capture(eng):
    got = {"commit": [], "preedit": [], "lookup": []}
    eng.commit_text = lambda t: got["commit"].append(t.get_text())
    eng.update_preedit_text_with_mode = lambda t, pos, vis, mode: got["preedit"].append((t.get_text(), vis))
    eng.hide_preedit_text = lambda: got["preedit"].append(("", False))
    eng.update_lookup_table = lambda tbl, vis: got["lookup"].append((tbl.get_number_of_candidates(), vis))
    eng.hide_lookup_table = lambda: got["lookup"].append((0, False))
    eng.update_property = lambda prop: None
    eng.register_properties = lambda props: None
    return got


KYOUHA_PDF = (("k", 0), ("y", 0), ("o", 0), ("u", 0), ("h", 0), ("a", 0),
              ("P", 1), ("D", 1), ("F", 1))


@unittest.skipUnless(HAS_IBUS, "PyGObject / IBus 1.0 がない環境")
class IBusEngineTest(unittest.TestCase):
    def setUp(self):
        import exner.ibus_main as im
        self.im = im
        im.ExnerIBusEngine.daemon_launcher = None

    def _keys(self, eng, keys):
        for ch, shift in keys:
            kv = getattr(IBus, "KEY_" + ch)
            self.assertTrue(eng.do_process_key_event(kv, 0, IBus.ModifierType.SHIFT_MASK if shift else 0))

    def test_password_field_is_left_alone(self):
        eng = self.im.ExnerIBusEngine()
        got = _capture(eng)
        asked = []
        real = eng.core.request
        eng.core.request = lambda client, line: asked.append(line) or real(client, line)
        for purpose in (IBus.InputPurpose.PASSWORD, IBus.InputPurpose.PIN):
            eng.do_set_content_type(purpose, 0)
            asked.clear()
            for ch in "a1":
                self.assertFalse(eng.do_process_key_event(getattr(IBus, "KEY_" + ch), 0, 0))
            self.assertEqual((asked, got["commit"]), ([], []))
            eng.do_set_content_type(IBus.InputPurpose.FREE_FORM, 0)
        self.assertTrue(eng.do_process_key_event(IBus.KEY_a, 0, 0))

    def test_constants_match_engine(self):
        from exner import engine
        im = self.im
        for name in ("VK_BACK", "VK_TAB", "VK_RETURN", "VK_ESCAPE", "VK_SPACE", "VK_PRIOR", "VK_NEXT",
                     "VK_END", "VK_HOME", "VK_LEFT", "VK_UP", "VK_RIGHT", "VK_DOWN", "VK_DELETE",
                     "VK_F6", "VK_F7", "VK_F8", "VK_F9", "VK_F10", "VK_CAPITAL", "VK_KANA",
                     "VK_CONVERT", "VK_NONCONVERT", "VK_LALT", "VK_RALT", "VK_DBE_ALPHANUMERIC",
                     "VK_DBE_KATAKANA", "VK_DBE_HIRAGANA", "VK_OEM_3",
                     "SHIFT", "CTRL", "ALT", "WIN", "CAPS", "PAGE_SIZE"):
            self.assertEqual(getattr(im, name), getattr(engine, name), name)
        for s in ("a\tb\\c\nd\re", ""):
            self.assertEqual(im.escape(s), engine.escape(s))
            self.assertEqual(im.unescape(im.escape(s)), s)

    def test_frontend_does_not_load_converter(self):
        # 配布版の窓口はシステムの Python で動くので、変換部(MeCab など)を読み込んではいけない
        import subprocess
        code = ("import sys; sys.path.insert(0, %r); import exner.ibus_main; "
                "bad = [m for m in ('MeCab', 'onnxruntime', 'numpy', 'exner.engine') if m in sys.modules]; "
                "print(','.join(bad))") % os.path.join(os.path.dirname(os.path.dirname(__file__)), "src")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, "")

    def test_key_mapping_and_conversion_flow(self):
        im = self.im
        self.assertEqual(im._map_key(IBus.KEY_k, 0), (75, 0, "k"))
        self.assertEqual(im._map_key(IBus.KEY_A, IBus.ModifierType.SHIFT_MASK), (65, 1, "A"))
        self.assertEqual(im._map_key(IBus.KEY_yen, 0), (0xBA, 0, "\\"))
        self.assertEqual(im._map_key(IBus.KEY_space, IBus.ModifierType.CONTROL_MASK), (im.VK_SPACE, im.CTRL, ""))
        self.assertEqual(im._map_key(IBus.KEY_grave, IBus.ModifierType.MOD1_MASK), (im.VK_OEM_3, im.ALT, ""))

        eng = im.ExnerIBusEngine()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        eng.core.settings.path = os.path.join(tmp.name, "settings.json")  # 本人の設定を書き換えない
        eng.core.settings["ai_enabled"] = False
        eng.core.settings["live_conversion"] = False
        got = _capture(eng)

        # 「kyouha」+ 大文字「PDF」→ かな + 半角の英字(大文字は英語の語なので半角のまま)
        self._keys(eng, KYOUHA_PDF)
        self.assertEqual(got["preedit"][-1], ("きょうはPDF", True))

        # Space で変換 → 候補テーブルが出る
        self.assertTrue(eng.do_process_key_event(IBus.KEY_space, 0, 0))
        deadline = time.monotonic() + 2.0
        while eng.core.waiting and time.monotonic() < deadline:
            time.sleep(0.01)
        eng._pull_async_state()
        self.assertGreater(got["lookup"][-1][0], 0)
        self.assertTrue(got["lookup"][-1][1])

        # Return で確定
        self.assertTrue(eng.do_process_key_event(IBus.KEY_Return, 0, 0))
        self.assertEqual(len(got["commit"]), 1)
        self.assertIn("PDF", got["commit"][0])
        self.assertEqual(got["preedit"][-1], ("", False))

    def test_kana_input_uses_key_position(self):
        """かな入力は IBus の keycode(evdev のキーの場所)で決める。文字にならない Shift+0 も を になる。"""
        eng = self.im.ExnerIBusEngine()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        eng.core.settings.path = os.path.join(tmp.name, "settings.json")  # 本人の設定を書き換えない
        eng.core.settings["ai_enabled"] = False
        eng.core.settings["live_conversion"] = False
        eng.core.settings["kana_input"] = True
        self.addCleanup(eng.core.settings.__setitem__, "kana_input", False)  # core はほかのテストと共有
        got = _capture(eng)
        self.assertTrue(eng.do_process_key_event(IBus.KEY_t, 20, 0))  # t の場所 → か
        self.assertTrue(eng.do_process_key_event(IBus.KEY_bracketleft, 26, 0))  # @ の場所 → 濁点
        self.assertTrue(eng.do_process_key_event(IBus.KEY_VoidSymbol, 11, IBus.ModifierType.SHIFT_MASK))
        self.assertEqual(got["preedit"][-1], ("がを", True))


@unittest.skipUnless(HAS_IBUS, "PyGObject / IBus 1.0 がない環境")
class IBusDaemonFrontendTest(unittest.TestCase):
    """配布版の形: IBus の窓口は常駐プロセス(posix_ipc)にソケットで頼む。"""

    def setUp(self):
        import exner.ibus_main as im
        from exner import posix_ipc
        self.im = im
        self.tmp = tempfile.TemporaryDirectory()
        self.sock_path = os.path.join(self.tmp.name, "exner.sock")
        self.daemon = posix_ipc.HeadlessDaemon(socket_path=self.sock_path)
        # 本人の設定ファイルを読み書きしない(切り替えのテストが本物の設定を変えてしまう)
        from exner.config import DEFAULTS
        self.daemon.settings.path = os.path.join(self.tmp.name, "settings.json")
        self.daemon.settings.data = dict(DEFAULTS)
        self.daemon.settings["ai_enabled"] = False
        self.daemon.settings["live_conversion"] = False
        self.daemon.server.start()
        im.ExnerIBusEngine.daemon_launcher = "/nonexistent/exner-daemon"
        self._old_path = im.SOCKET_PATH
        im.SOCKET_PATH = self.sock_path
        im.DaemonCore.__init__.__defaults__ = (self.sock_path,)

    def tearDown(self):
        self.im.ExnerIBusEngine.daemon_launcher = None
        self.im.DaemonCore.__init__.__defaults__ = (self._old_path,)
        if self.daemon.server.sock:
            self.daemon.server.sock.close()
        self.tmp.cleanup()

    def _run_loop_until(self, cond, timeout=3.0):
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + timeout
        while not cond() and time.monotonic() < deadline:
            ctx.iteration(False)
            time.sleep(0.005)

    def test_conversion_through_daemon(self):
        eng = self.im.ExnerIBusEngine()
        self.assertIsInstance(eng.core, self.im.DaemonCore)
        got = _capture(eng)
        for ch, shift in KYOUHA_PDF:
            kv = getattr(IBus, "KEY_" + ch)
            self.assertTrue(eng.do_process_key_event(kv, 0, IBus.ModifierType.SHIFT_MASK if shift else 0))
        self.assertEqual(got["preedit"][-1], ("きょうはPDF", True))

        self.assertTrue(eng.do_process_key_event(IBus.KEY_space, 0, 0))
        self._run_loop_until(lambda: got["lookup"] and got["lookup"][-1][0] > 0)
        self.assertGreater(got["lookup"][-1][0], 0)

        self.assertTrue(eng.do_process_key_event(IBus.KEY_Return, 0, 0))
        self.assertEqual(len(got["commit"]), 1)
        self.assertIn("PDF", got["commit"][0])

    def test_menu_toggles_reach_daemon(self):
        eng = self.im.ExnerIBusEngine()
        _capture(eng)
        eng.do_property_activate("exner.ai", IBus.PropState.CHECKED)
        self.assertTrue(self.daemon.settings["ai_enabled"])
        eng.do_property_activate("exner.live", IBus.PropState.CHECKED)
        self.assertTrue(self.daemon.settings["live_conversion"])
        eng.do_property_activate("exner.ai", IBus.PropState.UNCHECKED)
        self.assertFalse(self.daemon.settings["ai_enabled"])

    def test_candidate_size_menu(self):
        """入力メニューの「候補ウィンドウの大きさ」。選んだ大きさが常駐プロセスに届き、IBus のパネルの文字に掛かる。"""
        from unittest import mock
        eng = self.im.ExnerIBusEngine()
        _capture(eng)
        with mock.patch.object(self.im, "apply_panel_font") as apply:
            eng.do_property_activate("exner.size.small", IBus.PropState.UNCHECKED)  # 外れた項目の知らせは無視
            self.assertEqual(self.daemon.settings["candidate_size"], "medium")
            apply.assert_not_called()
            eng.do_property_activate("exner.size.xlarge", IBus.PropState.CHECKED)
        self.assertEqual(self.daemon.settings["candidate_size"], "xlarge")
        apply.assert_called_once_with(1.4)
        self.assertEqual(eng.prop_sizes["xlarge"].get_state(), IBus.PropState.CHECKED)
        self.assertEqual(eng.prop_sizes["medium"].get_state(), IBus.PropState.UNCHECKED)

    def test_space_width_menu_and_keypad(self):
        eng = self.im.ExnerIBusEngine()
        got = _capture(eng)
        self.addCleanup(self.daemon.settings.__setitem__, "space_mode", "auto")
        self.assertEqual(self.daemon.settings["space_mode"], "auto")
        eng.do_property_activate("exner.space.half", IBus.PropState.CHECKED)
        self.assertFalse(eng.do_process_key_event(IBus.KEY_space, 57, 0))
        eng.do_property_activate("exner.space.half", IBus.PropState.UNCHECKED)
        eng.do_property_activate("exner.space.full", IBus.PropState.CHECKED)
        self.assertEqual(self.daemon.settings["space_mode"], "full")
        self.assertEqual(eng.prop_spaces["half"].get_state(), IBus.PropState.UNCHECKED)
        self.assertTrue(eng.do_process_key_event(IBus.KEY_space, 57, 0))
        self.assertEqual(got["commit"][-1], "\u3000")
        num = IBus.ModifierType.MOD2_MASK  # NumLock
        self.assertFalse(eng.do_process_key_event(IBus.KEY_KP_Subtract, 74, num))
        eng.do_process_key_event(IBus.KEY_a, 30, 0)
        for kv, code in ((IBus.KEY_KP_1, 79), (IBus.KEY_KP_Subtract, 74), (IBus.KEY_KP_Divide, 98)):
            self.assertTrue(eng.do_process_key_event(kv, code, num))
        self.assertEqual(got["preedit"][-1][0], "あ1-/")
        eng.do_process_key_event(IBus.KEY_Escape, 1, 0)

    def test_panel_font_is_restored(self):
        """大きさを変える前の IBus の文字の設定を取っておき、標準に戻したら元に戻す(メモリの GSettings で)。"""
        from gi.repository import Gio
        src = Gio.SettingsSchemaSource.get_default()
        if src is None or src.lookup(self.im.PANEL_SCHEMA, True) is None:
            self.skipTest("IBus の設定のスキーマがない環境")
        backend = Gio.memory_settings_backend_new()
        gs = Gio.Settings.new_with_backend(self.im.PANEL_SCHEMA, backend)
        gs.set_string("custom-font", "Noto Sans CJK JP 12")
        gs.set_boolean("use-custom-font", True)
        saved = os.path.join(self.tmp.name, "panel.json")
        from unittest import mock
        with mock.patch.object(Gio.Settings, "new", lambda schema: Gio.Settings.new_with_backend(schema, backend)):
            self.assertTrue(self.im.apply_panel_font(1.2, saved))
            self.assertEqual(gs.get_string("custom-font"), "Noto Sans CJK JP 14.4")
            self.assertTrue(self.im.apply_panel_font(1.4, saved))  # 掛けるのは元の大きさに(重ねて掛けない)
            self.assertEqual(gs.get_string("custom-font"), "Noto Sans CJK JP 16.8")
            self.assertTrue(self.im.apply_panel_font(1.0, saved))
            self.assertEqual(gs.get_string("custom-font"), "Noto Sans CJK JP 12")
            self.assertTrue(gs.get_boolean("use-custom-font"))
            self.assertFalse(os.path.exists(saved))

    def test_split_font(self):
        self.assertEqual(self.im.split_font("Noto Sans CJK JP Bold 11"), ("Noto Sans CJK JP Bold", 11.0))
        self.assertEqual(self.im.split_font("Sans"), ("Sans", 11.0))

    def test_feedback_opens_browser_with_version_only(self):
        from unittest import mock
        eng = self.im.ExnerIBusEngine()
        _capture(eng)
        with mock.patch.object(self.im.subprocess, "Popen") as popen:
            eng.do_property_activate("exner.feedback", IBus.PropState.UNCHECKED)
        args = popen.call_args[0][0]
        self.assertEqual(args[0], "xdg-open")
        self.assertEqual(args[1], f"https://exner.jp/feedback?v={self.im.__version__}&os=linux")

    def test_dictionary_menu_opens_window(self):
        """入力メニューの「ユーザー辞書…」: 配布版は常駐プロセスのスクリプトの隣の exner-dict を、無ければこの Python で開く。"""
        from unittest import mock
        eng = self.im.ExnerIBusEngine()
        _capture(eng)
        self.assertIn("ユーザー辞書", eng.prop_dict.get_label().get_text())
        with mock.patch.object(self.im.subprocess, "Popen") as popen:
            eng.do_property_activate("exner.dict", IBus.PropState.UNCHECKED)
        self.assertEqual(popen.call_args[0][0], [sys.executable, "-m", "exner.dict_window"])
        with tempfile.TemporaryDirectory() as d:
            side = os.path.join(d, "exner-dict")
            with open(side, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(side, 0o755)
            with mock.patch.object(self.im.subprocess, "Popen") as popen:
                self.im.open_dictionary(os.path.join(d, "exner-daemon"))
            self.assertEqual(popen.call_args[0][0], [side])

    def test_150_menus_click_and_shortcuts(self):
        """1.5.0: シークレット・予測・句読点・キー設定メニュー、候補クリック、Ctrl+Space、Alt+`、Ctrl+F7。"""
        from unittest import mock
        eng = self.im.ExnerIBusEngine()
        got = _capture(eng)
        eng.do_property_activate("exner.secret", IBus.PropState.CHECKED)
        self.assertTrue(self.daemon.settings["secret_mode"])
        eng.do_property_activate("exner.secret", IBus.PropState.UNCHECKED)
        self.assertFalse(self.daemon.settings["secret_mode"])
        eng.do_property_activate("exner.suggest", IBus.PropState.UNCHECKED)
        self.assertFalse(self.daemon.settings["suggest_enabled"])
        eng.do_property_activate("exner.punct.comma_period", IBus.PropState.CHECKED)
        self.assertEqual(self.daemon.settings["punct_mode"], "comma_period")
        eng.do_property_activate("exner.keymap.atok", IBus.PropState.CHECKED)
        self.assertEqual(self.daemon.settings["keymap_preset"], "atok")

        # Ctrl+F7: オン時は辞書を開き、Alt+` でオフにしたときはアプリに譲る
        with mock.patch.object(self.im.subprocess, "Popen") as popen:
            self.assertTrue(eng.do_process_key_event(IBus.KEY_F7, 0, IBus.ModifierType.CONTROL_MASK))
            self.assertEqual(popen.call_count, 1)
            # Alt+` でオフ
            self.assertTrue(eng.do_process_key_event(IBus.KEY_grave, 0, IBus.ModifierType.MOD1_MASK))
            self.assertFalse(self.daemon.engine.enabled)
            self.assertFalse(eng.do_process_key_event(IBus.KEY_F7, 0, IBus.ModifierType.CONTROL_MASK))
            self.assertEqual(popen.call_count, 1)
            # Ctrl+Space で再びオン
            self.assertTrue(eng.do_process_key_event(IBus.KEY_space, 0, IBus.ModifierType.CONTROL_MASK))
            self.assertTrue(self.daemon.engine.enabled)

        # 変換中の候補クリックで確定
        for ch in "tesuto":
            eng.do_process_key_event(getattr(IBus, "KEY_" + ch), 0, 0)
        eng.do_process_key_event(IBus.KEY_space, 0, 0)
        self._run_loop_until(lambda: got["lookup"] and got["lookup"][-1][0] > 0)
        eng.do_candidate_clicked(0, 1, 0)
        self.assertTrue(got["commit"])

    def test_update_menu_talks_to_daemon(self):
        calls = []
        up = self.daemon.updates
        up._check = lambda *a, **k: calls.append("check") or {"version": "9.9.9", "url": "u", "size": 1, "sha256": "0"}
        up._notify = lambda *a: None
        eng = self.im.ExnerIBusEngine()
        _capture(eng)
        self.assertEqual(self.im.update_label({}), "新しいバージョンを確かめる")
        self.assertEqual(self.im.update_label({"version": "1.0.1", "state": "x"}), "Exner IME 1.0.1 に更新する…（x）")
        eng.do_property_activate("exner.update_auto", IBus.PropState.UNCHECKED)
        self.assertFalse(self.daemon.settings["update_check"])
        eng.do_property_activate("exner.update", IBus.PropState.UNCHECKED)
        for _ in range(100):
            if calls and not up.status()["busy"]:
                break
            time.sleep(0.02)
        self.assertEqual(calls, ["check"])
        self.assertEqual(eng._refresh_update().get("version"), "9.9.9")
        self.assertIn("9.9.9", eng.prop_update.get_label().get_text())

    def test_no_daemon_passes_keys_through(self):
        self.daemon.server.sock.close()
        os.unlink(self.sock_path)
        eng = self.im.ExnerIBusEngine()
        _capture(eng)
        self.assertFalse(eng.do_process_key_event(IBus.KEY_k, 0, 0))


if __name__ == "__main__":
    unittest.main()

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"))

try:
    import gi
    gi.require_version("IBus", "1.0")
    from gi.repository import IBus
    HAS_IBUS = True
except Exception:
    HAS_IBUS = False


@unittest.skipUnless(HAS_IBUS, "PyGObject / IBus 1.0 がない環境")
class IBusEngineTest(unittest.TestCase):
    def test_key_mapping_and_conversion_flow(self):
        import exner.ibus_main as im

        self.assertEqual(im._map_key(IBus.KEY_k, 0), (75, 0, "k"))
        self.assertEqual(im._map_key(IBus.KEY_A, IBus.ModifierType.SHIFT_MASK), (65, 1, "A"))
        self.assertEqual(im._map_key(IBus.KEY_yen, 0), (0xBA, 0, "\\"))
        self.assertEqual(im._map_key(IBus.KEY_space, IBus.ModifierType.CONTROL_MASK), (0xF3, 0, ""))

        eng = im.ExnerIBusEngine()
        eng._shared_settings["ai_enabled"] = False
        eng._shared_settings["live_conversion"] = False

        committed = []
        preedits = []
        lookups = []
        eng.commit_text = lambda t: committed.append(t.get_text())
        eng.update_preedit_text_with_mode = lambda t, pos, vis, mode: preedits.append((t.get_text(), vis))
        eng.hide_preedit_text = lambda: preedits.append(("", False))
        eng.update_lookup_table = lambda tbl, vis: lookups.append((tbl.get_number_of_candidates(), vis))
        eng.hide_lookup_table = lambda: lookups.append((0, False))

        # 「kyouha」+ 大文字「PDF」→ かな + 全角英字
        for kv, st in (
            (IBus.KEY_k, 0), (IBus.KEY_y, 0), (IBus.KEY_o, 0), (IBus.KEY_u, 0),
            (IBus.KEY_h, 0), (IBus.KEY_a, 0),
            (IBus.KEY_P, IBus.ModifierType.SHIFT_MASK),
            (IBus.KEY_D, IBus.ModifierType.SHIFT_MASK),
            (IBus.KEY_F, IBus.ModifierType.SHIFT_MASK),
        ):
            self.assertTrue(eng.do_process_key_event(kv, 0, st))
        self.assertEqual(preedits[-1], ("きょうはＰＤＦ", True))

        # Space で変換 → 候補テーブルが出る
        self.assertTrue(eng.do_process_key_event(IBus.KEY_space, 0, 0))
        deadline = time.monotonic() + 2.0
        while eng.core.waiting and time.monotonic() < deadline:
            time.sleep(0.01)
        eng._pull_async_state()
        self.assertGreater(lookups[-1][0], 0)
        self.assertTrue(lookups[-1][1])

        # Return で確定
        self.assertTrue(eng.do_process_key_event(IBus.KEY_Return, 0, 0))
        self.assertEqual(len(committed), 1)
        self.assertIn("ＰＤＦ", committed[0])
        self.assertEqual(preedits[-1], ("", False))


if __name__ == "__main__":
    unittest.main()

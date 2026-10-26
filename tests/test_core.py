import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from sakiyomi import ai, engine as engine_mod, win32  # noqa: E402
from sakiyomi.config import Settings  # noqa: E402
from sakiyomi.converter import Converter  # noqa: E402
from sakiyomi.romaji import Romaji  # noqa: E402


def kana(s):
    r = Romaji()
    for c in s:
        r.feed(c)
    return r.flush()


class RomajiTest(unittest.TestCase):
    def test_basic(self):
        for src, want in [("asitaekimaede", "あしたえきまえで"), ("konnnichiha", "こんにちは"), ("kitte", "きって"),
                          ("shinbun", "しんぶん"), ("ryokou", "りょこう"), ("tsukue", "つくえ"), ("chotto-", "ちょっとー"),
                          ("nyuugaku", "にゅうがく"), ("kanzi", "かんじ"), ("tesutochuu", "てすとちゅう"),
                          ("kyouha,iitenki.", "きょうは、いいてんき。"), ("n", "ん")]:
            self.assertEqual(kana(src), want, src)

    def test_backspace(self):
        r = Romaji()
        for c in "kak":
            r.feed(c)
        r.backspace()
        self.assertEqual(r.text(), "か")
        r.backspace()
        self.assertTrue(r.empty())


class ConverterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Converter()

    def test_segments_and_candidates(self):
        segs = self.c.convert(["あしたえきまえでたなかさんとあう"])
        self.assertEqual([r for r, _ in segs], ["あした", "えきまえで", "たなかさんと", "あう"])
        self.assertIn("会う", segs[-1][1])
        self.assertEqual(self.c.convert(["てすとちゅう"])[0][1][0], "テスト")

    def test_fixed_segments(self):
        segs = self.c.convert(["きょう", "ははいしゃに"], auto=False)
        self.assertEqual([r for r, _ in segs], ["きょう", "ははいしゃに"])
        self.assertEqual(self.c.convert(["はいしゃに"], auto=False)[0][0], "はいしゃに")

    def test_kana_always_offered(self):
        cands = self.c.candidates("きのう")
        self.assertIn("きのう", cands)
        self.assertIn("キノウ", cands)


class FakeSettings(Settings):
    def __init__(self):
        super().__init__(os.path.join(tempfile.mkdtemp(), "settings.json"))


class EngineTest(unittest.TestCase):
    """キーを直接 on_key に渡し、アプリに送られた文字を記録して確かめる(画面と通信は使わない)。"""

    @classmethod
    def setUpClass(cls):
        cls.converter = Converter()

    def setUp(self):
        self.app_text = ""

        def fake_send(text, backspaces=0):
            self.app_text = self.app_text[:len(self.app_text) - backspaces] if backspaces else self.app_text
            self.app_text += text

        self.patches = [(win32, "send_text", fake_send), (engine_mod, "key_down", lambda vk: False),
                        (win32, "foreground_is_own_process", lambda: False), (win32, "windows_ime", lambda *a: None),
                        (ai, "rerank", lambda ctx, segs: None)]
        self.saved = [(m, n, getattr(m, n)) for m, n, _ in self.patches]
        for m, n, v in self.patches:
            setattr(m, n, v)
        engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        self.e = engine_mod.Engine(self.converter, settings, lambda what: None)
        self.e.set_enabled(True)

    def tearDown(self):
        for m, n, v in self.saved:
            setattr(m, n, v)

    def type(self, s):
        for c in s:
            vk = {" ": 0x20, ",": 0xBC, ".": 0xBE, "-": 0xBD}.get(c, ord(c.upper()))
            self.assertTrue(self.e.on_key(vk))

    def wait(self):
        for _ in range(100):
            if self.e.segments is not None and not self.e.waiting:
                return
            time.sleep(0.01)

    def test_inline_kana_and_commit(self):
        self.type("tesuto")
        self.assertEqual(self.app_text, "てすと")
        self.e.on_key(0x20)
        self.wait()
        self.assertEqual(self.app_text, "テスト")
        self.e.on_key(0x0D)
        self.assertEqual(self.app_text, "テスト")
        self.assertFalse(self.e.composing())
        self.assertEqual(self.e.context, "テスト")

    def test_escape_removes_inline_text(self):
        self.type("abc")
        self.e.on_key(0x1B)
        self.assertEqual(self.app_text, "")

    def test_next_candidate_and_learning(self):
        self.type("au")
        self.e.on_key(0x20)
        self.wait()
        first = self.app_text
        self.e.on_key(0x20)  # 次の候補
        second = self.app_text
        self.assertNotEqual(first, second)
        self.e.on_key(0x0D)
        self.assertEqual(self.e.learned["あう"][second], 1)
        self.type("au")
        self.e.on_key(0x20)
        self.wait()
        self.assertTrue(self.app_text.endswith(second))  # 覚えた変換が先頭に来る

    def test_passthrough_when_off(self):
        self.e.set_enabled(False)
        self.assertFalse(self.e.on_key(ord("A")))

    def test_ai_needs_confidence(self):
        seg = engine_mod.Segment("あって", ["あって", "会って", "合って"])
        engine_mod.Engine.apply_ai(seg, {"会って": 0.64, "あって": 0.25, "合って": 0.08})
        self.assertEqual(seg.text, "あって")
        seg = engine_mod.Segment("あう", ["合う", "会う"])
        engine_mod.Engine.apply_ai(seg, {"会う": 0.98, "合う": 0.01})
        self.assertEqual(seg.text, "会う")
        self.assertTrue(seg.ai_moved)


if __name__ == "__main__":
    unittest.main()

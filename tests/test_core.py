import ctypes
import os
import sys
import tempfile
import threading
import time
import unittest
from ctypes import wintypes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import ai, engine as engine_mod, local_lm, win32  # noqa: E402
from exner.config import Settings  # noqa: E402
from exner.converter import Converter  # noqa: E402
from exner.romaji import Romaji, to_katakana  # noqa: E402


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

    def test_dictionary_path_with_spaces(self):
        """Program Files のような空白入りの場所でも辞書を読めること(MeCab は空白で引数を区切る)。"""
        import shutil
        from exner import converter
        src = converter._dict_dir()
        spaced = os.path.join(tempfile.mkdtemp(), "Program Files", "dic")
        shutil.copytree(src, spaced)
        path = converter._without_spaces(spaced)
        self.assertNotIn(" ", path)
        self.assertTrue(os.path.exists(os.path.join(path, "sys.dic")))

    def test_kana_always_offered(self):
        cands = self.c.candidates("きのう")
        self.assertIn("きのう", cands)
        self.assertIn("キノウ", cands)

    def test_homophones_offered(self):
        for reading, words in [("かえる", ["変える", "帰る", "蛙", "還る", "返る"]), ("はし", ["橋", "箸", "端"]),
                               ("きしゃ", ["記者", "汽車", "貴社", "帰社"]), ("きのう", ["機能", "昨日", "帰納"]),
                               ("ときには、", ["時には、"])]:
            cands = self.c.candidates(reading)
            for w in words:
                self.assertIn(w, cands, reading)

    def test_rare_dictionary_words_offered(self):
        """Mozc の N-best に入らない珍しい語も、辞書にあれば選べること(助詞・活用語尾つきでも)。"""
        for reading, words in [("こうしょう", ["哄笑", "咬傷", "口誦"]), ("こうしょうを", ["哄笑を", "工廠を"]),
                               ("かえった", ["孵った"]), ("ときには、", ["朱鷺には、"]), ("き", ["癸", "暉"])]:
            cands = self.c.candidates(reading)
            for w in words:
                self.assertIn(w, cands, reading)

    def test_local_model_scores_only_mozc_top_and_kana(self):
        """辞書から足した珍しい語は選べるが、手元のモデルは採点しない(紛らわしい候補で決められる文節が減るため)。"""
        cands = self.c.candidates("こうしょうを")
        top = local_lm.scored(cands)
        self.assertIn("交渉を", top)
        self.assertNotIn("哄笑を", top)
        self.assertLessEqual(len(top), local_lm.MAX_CANDS)
        self.assertEqual(local_lm.scored(["a", "b", "c"]), ["a", "b", "c"])  # 普通のリストは MAX_CANDS まで

    def test_odd_splits_come_after_kana(self):
        """「か得る」「は死」のような切り方の候補は、1語の候補とひらがな・カタカナより後ろ。"""
        for reading, word, odd in [("かえる", "蛙", "か得る"), ("はし", "箸", "は死"), ("きしゃ", "帰社", "き者")]:
            cands = self.c.candidates(reading)
            self.assertLess(cands.index(word), cands.index(odd), reading)
            self.assertLess(cands.index(to_katakana(reading)), cands.index(odd), reading)
        self.assertEqual(self.c.candidates("はし")[0], "はし")  # Mozc の1位はそのまま
        self.assertEqual(self.c.candidates("つくりそだてる")[:2], ["創り育てる", "作り育てる"])  # 2語の変換は残す


class FakeSettings(Settings):
    def __init__(self):
        super().__init__(os.path.join(tempfile.mkdtemp(), "settings.json"))


class FakeApp:
    """入力方式の代わりに、パイプと同じ1行の命令を送り、返ってきた確定・入力中の文字で「文書」を作る。"""

    def __init__(self, engine, client="1:1"):
        self.e, self.client = engine, client
        self.doc, self.comp = "", ""

    def key(self, vk, mods=0):
        if self.e.handle(self.client, f"TEST\t{vk}\t{mods}") != "1":
            self.doc += chr(vk).lower() if 0x41 <= vk <= 0x5A else ""  # アプリにそのまま届く
            return False
        self.apply(self.e.handle(self.client, f"KEY\t{vk}\t{mods}\t{engine_mod.escape(self.doc)}"))
        return True

    def apply(self, resp):
        eat, commit, comp = resp.split("\t")
        self.doc += engine_mod.unescape(commit)
        self.comp = engine_mod.unescape(comp)

    def type(self, s):
        for c in s:
            self.key({" ": 0x20, ",": 0xBC, ".": 0xBE, "-": 0xBD}.get(c, ord(c.upper())))

    def wait(self):
        for _ in range(200):
            if self.e.segments is not None and not self.e.waiting:
                return
            time.sleep(0.01)


class EngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.converter = Converter()

    def setUp(self):
        self.saved_rerank = ai.rerank
        ai.rerank = lambda ctx, segs, on_local=None: None
        engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        self.pushed = []
        self.e = engine_mod.Engine(self.converter, settings, lambda what: None, self.pushed.append)
        self.app = FakeApp(self.e)

    def tearDown(self):
        ai.rerank = self.saved_rerank

    def test_composition_and_commit(self):
        self.app.type("tesuto")
        self.assertEqual((self.app.doc, self.app.comp), ("", "てすと"))
        self.app.key(0x20)
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "テスト")
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("テスト", ""))
        self.assertEqual(self.e.context, "テスト")

    def test_escape_clears_composition(self):
        self.app.type("abc")
        self.app.key(0x1B)
        self.assertEqual((self.app.doc, self.app.comp), ("", ""))

    def test_hankaku_switches_to_english(self):
        self.app.key(0xF3)  # 半角/全角
        self.assertFalse(self.e.enabled)
        self.assertFalse(self.app.key(ord("A")))  # 英字はアプリにそのまま届く
        self.app.key(0xF4)
        self.assertTrue(self.e.enabled)
        self.assertTrue(self.app.key(ord("A")))

    def test_toggle_commits_composition(self):
        self.app.type("ka")
        self.app.key(0xF3)
        self.assertEqual((self.app.doc, self.app.comp), ("か", ""))

    def test_ctrl_and_digits_pass_through(self):
        self.assertFalse(self.app.key(ord("C"), engine_mod.CTRL))
        self.assertFalse(self.app.key(0x31))
        self.assertFalse(self.app.key(ord("A"), engine_mod.SHIFT))  # 大文字はそのまま

    def test_next_candidate_and_learning(self):
        self.app.type("au ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        first = self.app.comp
        self.app.key(0x20)  # 次の候補
        second = self.app.comp
        self.assertNotEqual(first, second)
        self.app.key(0x0D)
        self.assertEqual(self.e.learned["あう"][second], 1)
        self.app.type("au ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, second)  # 覚えた変換が先頭に来る

    def test_document_context_is_used(self):
        self.app.doc = "明日、駅前で"
        self.app.type("a")
        self.assertEqual(self.e.context, "明日、駅前で")

    def test_other_client_resets(self):
        self.app.type("ka")
        other = FakeApp(self.e, "2:2")
        other.type("sa")
        self.assertEqual(self.e.display_text(), "さ")
        self.assertEqual(self.e.handle("1:1", "STATE"), "0\t\t")

    def test_ai_needs_confidence(self):
        seg = engine_mod.Segment("あって", ["あって", "会って", "合って"])
        engine_mod.Engine.apply_ai(seg, {"会って": 0.64, "あって": 0.25, "合って": 0.08})
        self.assertEqual(seg.text, "あって")
        seg = engine_mod.Segment("あう", ["合う", "会う"])
        engine_mod.Engine.apply_ai(seg, {"会う": 0.98, "合う": 0.01})
        self.assertEqual(seg.text, "会う")
        self.assertTrue(seg.ai_moved)

    def test_late_ai_result_is_pushed(self):
        self.e.settings["ai_enabled"] = True
        ai.rerank = lambda ctx, segs, on_local=None: [{"会う": 0.98, "合う": 0.01} if r == "あう" else None for r, _ in segs]
        self.app.type("au ")
        for _ in range(200):
            if self.pushed:
                break
            time.sleep(0.01)
        self.assertEqual(self.pushed[-1], "1:1")
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "会う")


class LocalModelTest(unittest.TestCase):
    """手元のモデルで決められる文節は API に聞かず、迷う文節だけ聞くこと。"""

    @classmethod
    def setUpClass(cls):
        if not local_lm.load():
            raise unittest.SkipTest("models/lm がない(python tools/export_lm.py で作る)")

    def test_clear_case_is_decided_locally(self):
        segs = [("あう", ["合う", "会う", "遭う", "逢う"])]
        p = local_lm.decide("先週から連絡が取れずに心配していたが、来週の金曜日に駅前の喫茶店で", segs)[0]
        self.assertIsNotNone(p)
        self.assertEqual(max(p, key=p.get), "会う")
        self.assertTrue(p.local)

    def test_only_unsure_segments_go_to_api(self):
        segs = [("あう", ["合う", "会う", "遭う", "逢う"]), ("はやい", ["早い", "速い"]), ("、", ["、"])]
        local = local_lm.decide("来週の金曜日に駅前の喫茶店で", segs)
        asked, early = [], []
        saved_api, saved_key = ai._ask_api, ai.get_key
        ai._ask_api = lambda key, ctx, s, ask: asked.extend(ask) or [{"速い": 0.9, "早い": 0.1} for _ in ask]
        ai.get_key = lambda: "sk-test"
        try:
            result = ai.rerank("来週の金曜日に駅前の喫茶店で", segs, early.append)
        finally:
            ai._ask_api, ai.get_key = saved_api, saved_key
        self.assertEqual(asked, [i for i in (0, 1) if local[i] is None])
        self.assertIsNone(result[2])
        if any(local):
            self.assertEqual(early, [local])

    def test_local_result_skips_api_confidence_rule(self):
        seg = engine_mod.Segment("あう", ["合う", "会う", "遭う"])
        engine_mod.Engine.apply_ai(seg, local_lm.Probs({"会う": 0.7, "合う": 0.2, "遭う": 0.1}))
        self.assertEqual(seg.text, "会う")


class PipeTest(unittest.TestCase):
    """実際の名前付きパイプで、入力方式と同じやりとりができるか。"""

    def test_round_trip(self):
        server = win32.PipeServer(lambda client, line: f"{client}|{line}")
        server.start()
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        for _ in range(100):
            h = k32.CreateFileW(win32.pipe_name(), 0xC0000000, 0, None, 3, 0, None)
            if h != win32.INVALID_HANDLE_VALUE:
                break
            time.sleep(0.02)
        mode = wintypes.DWORD(2)
        k32.SetNamedPipeHandleState(h, ctypes.byref(mode), None, None)

        def call(text):
            n = wintypes.DWORD()
            data = text.encode("utf-8")
            k32.WriteFile(h, data, len(data), ctypes.byref(n), None)
            buf = ctypes.create_string_buffer(65536)
            k32.ReadFile(h, buf, len(buf), ctypes.byref(n), None)
            return buf.raw[:n.value].decode("utf-8")

        self.assertEqual(call("HELLO\t12:34"), "OK")
        self.assertEqual(call("KEY\t65\t0\t明日"), "12:34|KEY\t65\t0\t明日")
        k32.CloseHandle(h)


if __name__ == "__main__":
    unittest.main()
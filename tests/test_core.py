import datetime
import json
import ctypes
import os
import sys
import tempfile
import threading
import time
import unittest
from ctypes import wintypes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import engine as engine_mod, local_lm, werni, win32  # noqa: E402
from exner.history import History  # noqa: E402
from exner.config import Settings  # noqa: E402
from exner.converter import Converter, extra_candidates, is_extra  # noqa: E402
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
                          ("kyouha,iitenki.", "きょうは、いいてんき。"), ("n", "ん"), ("who", "うぉ"),
                          ("wo", "を"), ("whisuki-", "うぃすきー"), ("kwa", "くぁ"), ("wan", "わん")]:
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

    def test_symbols_offered_after_words(self):
        for reading, symbol in [("みぎ", "→"), ("あるふぁ", "α"), ("おめが", "Ω")]:
            cands = self.c.candidates(reading)
            self.assertIn(symbol, cands)
            self.assertLess(cands.index(to_katakana(reading)), cands.index(symbol))

    def test_date_and_time_candidates(self):
        now = datetime.datetime(2026, 10, 30, 22, 5)
        self.assertEqual(extra_candidates("きょう", now)[0], "2026年10月30日(金)")
        self.assertIn("令和8年10月30日", extra_candidates("きょう", now))
        self.assertEqual(extra_candidates("あした", now)[0], "2026年10月31日(土)")
        self.assertEqual(extra_candidates("きのう", now)[1], "2026/10/29")
        self.assertEqual(extra_candidates("いま", now), ["22:05", "午後10時5分"])
        self.assertEqual(extra_candidates("いま", datetime.datetime(2026, 1, 1, 0, 0))[1], "午前0時0分")
        self.assertEqual(extra_candidates("てすと", now), [])

    def test_extras_are_not_first(self):
        cands = self.c.candidates("きょう")
        self.assertIn("今日", cands)
        self.assertLess(cands.index("今日"), cands.index(extra_candidates("きょう")[0]))
        self.assertTrue(is_extra("きょう", extra_candidates("きょう")[0]))
        self.assertFalse(is_extra("きょう", "今日"))

    def test_kana_always_offered(self):
        cands = self.c.candidates("きのう")
        self.assertIn("きのう", cands)
        self.assertIn("キノウ", cands)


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
        self.saved = local_lm.rerank, local_lm.loading
        local_lm.rerank = lambda ctx, segs: [None] * len(segs)
        local_lm.loading = lambda: False
        engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        self.pushed = []
        self.e = engine_mod.Engine(self.converter, settings, lambda what: None, self.pushed.append)
        self.app = FakeApp(self.e)

    def tearDown(self):
        local_lm.rerank, local_lm.loading = self.saved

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
        self.assertEqual(self.app.comp, first)  # 1 回選んだだけでは先頭に出さない
        self.app.key(0x20)
        self.assertEqual(self.app.comp, second)
        self.app.key(0x0D)
        self.assertEqual(self.e.learned["あう"][second], 2)
        self.app.type("au ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, second)  # 2 回選んだら先頭に来る

    def test_single_kana_reading_is_not_learned(self):
        self.e.learned = {"に": {"ニ": 5}}
        seg = engine_mod.Segment("に", ["に", "ニ", "二"])
        self.e.apply_learning(seg)
        self.assertEqual(seg.text, "に")  # 前の版で覚えてしまった 1 文字の読みも使わない
        seg = engine_mod.Segment("に", ["に", "ニ", "二"])
        seg.idx, seg.touched = 1, True
        self.e.segments, self.e.focus = [seg], 0
        self.e.commit()
        self.assertEqual(self.e.learned, {"に": {"ニ": 5}})  # 数も増やさない

    def test_candidates_are_paged(self):
        seg = engine_mod.Segment("て", [f"候補{i}" for i in range(12)])
        self.e.segments, self.e.focus = [seg], 0
        self.e.romaji.kana = "て"
        seg.idx = 10
        cands = self.e.view()["cands"]
        self.assertEqual([c[1] for c in cands], ["候補9", "候補10", "候補11"])
        self.assertEqual([c[0] for c in cands], [1, 2, 3])
        self.assertTrue(cands[1][2])
        self.e.on_key_converting(0x33, 0)  # 3 はこのページの 3 番目
        self.assertEqual(seg.text, "候補11")
        self.e.on_key_converting(0x35, 0)  # このページに 5 番目は無い
        self.assertEqual(seg.text, "候補11")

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

    def test_ai_reorders(self):
        seg = engine_mod.Segment("あう", ["合う", "会う", "遭う"])
        engine_mod.Engine.apply_ai(seg, {"会う": 0.6, "合う": 0.3, "遭う": 0.1})
        self.assertEqual(seg.text, "会う")
        self.assertTrue(seg.ai_moved)

    def test_learned_choice_stays_first(self):
        seg = engine_mod.Segment("あう", ["合う", "会う"])
        seg.learned = True
        engine_mod.Engine.apply_ai(seg, {"会う": 0.999, "合う": 0.0009})
        self.assertEqual(seg.text, "合う")  # モデルが確実でも覚えた変換を残す
        self.assertFalse(seg.ai_moved)
        seg = engine_mod.Segment("みぎ", ["→", "右"])  # 記号はモデルの確率が無い
        seg.learned = True
        engine_mod.Engine.apply_ai(seg, {"右": 1.0})
        self.assertEqual(seg.text, "→")

    def test_last_choice_comes_first(self):
        self.e.learned = {"あう": {"会う": 5, "遭う": 2}}
        seg = engine_mod.Segment("あう", ["合う", "会う", "遭う"])
        self.e.apply_learning(seg)
        self.assertEqual(seg.text, "遭う")  # 回数ではなく、最後に選んだもの

    def test_rerank_waits_for_model(self):
        self.e.settings["ai_enabled"] = True
        local_lm.loading = lambda: True
        key, entry = self.e.ensure(["あう"], "")
        for _ in range(200):
            if entry["cands"] and not entry["ai_on"]:
                break
            time.sleep(0.01)
        self.assertFalse(entry["ai_on"])  # 読み込み後にもう一度並べ替える

    def test_late_ai_result_is_pushed(self):
        self.e.settings["ai_enabled"] = True
        local_lm.rerank = lambda ctx, segs: [{"会う": 0.98, "合う": 0.01} if r == "あう" else None for r, _ in segs]
        self.app.type("au ")
        for _ in range(200):
            if self.pushed:
                break
            time.sleep(0.01)
        self.assertEqual(self.pushed[-1], "1:1")
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "会う")


class WerniTest(unittest.TestCase):
    """Werni の、モデルを使わない部分(道筋・文節・候補)と engine とのつなぎ。点数は手で与える。"""

    EDGES = [(0, 3, "彼", 0), (0, 2, "かれ", 0), (2, 3, "は", 0), (0, 2, "彼", 0), (3, 7, "公園", 0), (3, 7, "講演", 0),
             (7, 8, "で", 0), (7, 8, "出", 0), (8, 9, "て", 0), (8, 9, "手", 0)]
    SCORES = [-9, 1, 2, 3, 5, 4, 2, 0, 1, 3]

    def analysis(self):
        return werni.Analysis("かれはこうえんでて", self.EDGES, self.SCORES)

    def test_best_path_and_bunsetsu(self):
        an = self.analysis()
        self.assertEqual(an.text(), "彼は公園で手")
        # かなの助詞は前にくっつけ、漢字の「手」は読みが助詞と同じでも独立させる
        self.assertEqual(an.bunsetsu(), [(0, 3), (3, 8), (8, 9)])

    def test_kbest_inside_a_span(self):
        an = self.analysis()
        self.assertEqual([t for _, t in an.kbest(3, 8)], ["公園で", "講演で", "公園出", "講演出"])
        self.assertEqual([t for _, t in an.kbest(0, 3)], ["彼は", "かれは", "彼"])
        self.assertEqual(an.kbest(3, 8, 1), [(7.0, "公園で")])

    def test_digits_stay_together(self):
        an = werni.Analysis("2024ねん", [(i, i + 1, c, 0) for i, c in enumerate("2024")] + [(4, 6, "年", 0)], [1] * 5)
        self.assertEqual(an.bunsetsu(), [(0, 4), (4, 6)])

    def test_unseen_reading_follows_the_draft(self):
        # 「にほん→日本」は学習に無い読みなので、モデルはかなのままを高く付ける。下書きの語なら、かなと同じ点数まで引き上げる
        class Fake:
            blind = {("にほん", "日本"), ("にほん", "二本")}

        edges = [(0, 3, "にほん", 2892), (0, 3, "二本", 3000), (0, 3, "日本", 730), (0, 1, "に", 0), (1, 3, "ほん", 0)]
        nocost = [0.5, -4.0, -3.0, 0.2, 1.0]
        werni.Werni.lift_blind(Fake(), "にほん", edges, nocost, {(0, 3, "日本")})
        self.assertEqual(nocost, [0.5, -4.0, 1.2, 0.2, 1.0])  # 下書きの「日本」だけ、に+ほん の 1.2 まで上がる

    def test_engine_uses_werni(self):
        class Fake:
            name, provider = "fake", "CPUExecutionProvider"

            def convert(self, mozc, context, readings, auto=True):
                self.context = context
                return [("あう", ["合う", "会う", "遭う"])], [{"会う": 0.9, "合う": 0.1}]

        fake, saved = Fake(), werni._model
        werni._model = fake
        try:
            engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
            settings = FakeSettings()
            settings["ai_enabled"] = True
            e = engine_mod.Engine(Converter(), settings, lambda what: None)
            app = FakeApp(e)
            app.doc = "友だちに"
            app.type("au ")
            app.wait()
            app.apply(e.handle("1:1", "STATE"))
            self.assertEqual(app.comp, "会う")
            self.assertEqual(fake.context, "友だちに")
            seg = e.segments[0]
            self.assertEqual((seg.mozc_top, seg.ai_moved, seg.cands), ("合う", True, ["会う", "合う", "遭う"]))
            self.assertEqual(e.cache[e.key]["engine"], "werni")
        finally:
            werni._model = saved

    def test_engine_falls_back_when_werni_fails(self):
        class Broken:
            name, provider = "broken", "CPUExecutionProvider"

            def convert(self, *a, **k):
                raise RuntimeError("boom")

        saved, saved_lm = werni._model, (local_lm.rerank, local_lm.loading)
        werni._model = Broken()
        local_lm.loading = lambda: True
        try:
            engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
            settings = FakeSettings()
            settings["ai_enabled"] = True
            e = engine_mod.Engine(Converter(), settings, lambda what: None)
            app = FakeApp(e)
            app.type("au ")
            app.wait()
            self.assertEqual(e.segments[0].reading, "あう")  # Mozc の変換で続ける
            self.assertEqual(e.cache[e.key]["error"], "werni")
        finally:
            werni._model = saved
            local_lm.rerank, local_lm.loading = saved_lm


class HistoryTest(unittest.TestCase):
    """変換の記録(history.py)。1 回の入力が 1 行になる。"""

    @classmethod
    def setUpClass(cls):
        cls.converter = Converter()

    def setUp(self):
        self.saved = local_lm.rerank, local_lm.loading
        local_lm.rerank = lambda ctx, segs: [None] * len(segs)
        local_lm.loading = lambda: False
        engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        self.dir = tempfile.mkdtemp()
        self.history = History(self.dir)
        self.e = engine_mod.Engine(self.converter, settings, lambda what: None, lambda c: None, self.history)
        self.app = FakeApp(self.e)

    def tearDown(self):
        local_lm.rerank, local_lm.loading = self.saved

    def records(self):
        self.history.flush()
        out = []
        for name in sorted(os.listdir(self.dir)):
            with open(os.path.join(self.dir, name), encoding="utf-8") as f:
                out += [json.loads(line) for line in f]
        return out

    def convert(self, romaji):
        self.app.type(romaji + " ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))

    def test_conversion_is_recorded(self):
        self.app.doc = "昨日は"
        self.convert("au")
        self.app.key(0x20)  # 2 番目の候補
        chosen = self.app.comp
        self.app.key(0x0D)
        (r,) = self.records()
        self.assertEqual((r["kind"], r["text"], r["doc"], r["context"]), ("convert", chosen, "昨日は", "昨日は"))
        (seg,) = r["segments"]
        self.assertEqual((seg["reading"], seg["text"], seg["idx"], seg["picks"], seg["touched"]),
                         ("あう", chosen, 1, 1, True))
        self.assertEqual(seg["cands"][1], chosen)
        self.assertEqual(len(r["keys"]), 5)  # a u Space Space Enter
        (conv,) = r["convs"]
        self.assertEqual((conv["readings"], conv["segs"]), (["あう"], ["あう"]))
        self.assertIsNotNone(conv["cands_ms"])

    def test_kana_cancel_and_chain(self):
        self.app.type("ka")
        self.app.key(0x0D)  # かなのまま確定
        self.app.type("sa")
        self.app.key(0x1B)  # 取り消し
        self.app.key(0xF3)  # 英字へ(入力にならないキーは残さない)
        self.app.key(0xF3)
        self.convert("au")
        self.app.type("ka")  # 変換中に次の文字: 確定して続ける
        self.app.key(0x0D)
        kinds = [(r["kind"], r["text"], r["chained"]) for r in self.records()]
        self.assertEqual(kinds[:2], [("kana", "か", False), ("cancel", "", False)])
        self.assertEqual(kinds[2][0], "convert")
        self.assertEqual(kinds[3], ("kana", "か", True))

    def test_edit_after_commit_is_noticed(self):
        self.app.doc = "前の文。"  # 文書が空のとき(送信して入力欄が空になったなど)は判定しない
        self.app.type("ka")
        self.app.key(0x0D)
        self.app.doc = self.app.doc[:-1]  # アプリで消した
        self.app.type("sa")
        self.app.key(0x0D)
        self.app.type("ta")
        self.app.key(0x0D)
        r = self.records()
        self.assertIsNone(r[0]["prev"])
        self.assertEqual((r[1]["prev"]["text"], r[1]["prev"]["intact"]), ("か", False))
        self.assertEqual((r[2]["prev"]["text"], r[2]["prev"]["intact"]), ("さ", True))

    def test_keys_after_commit_are_counted(self):
        self.app.type("ka")
        self.app.key(0x0D)
        self.app.key(0x08)  # BackSpace はアプリにそのまま届く
        self.app.doc = self.app.doc[:-1]
        self.app.key(0x5A, 2)  # Ctrl+Z
        self.app.type("sa")
        self.app.key(0x0D)
        r = self.records()
        after = r[1]["prev"]["after"]
        self.assertEqual((after["bs"], after["del"], after["undo"]), (1, 0, 1))
        self.assertIn("title", r[1])

    def test_keys_after_commit_key_only_and_both(self):
        # TEST を通らずに KEY だけ来るアプリ(Chrome・Electron)と、TEST と KEY の両方が来るアプリ
        self.app.type("ka")
        self.app.key(0x0D)
        self.e.handle("1:1", f"KEY\t{0x08}\t0\t{engine_mod.escape(self.app.doc)}")  # KEY だけ
        self.e.handle("1:1", f"TEST\t{0x08}\t0")  # TEST と KEY の両方: 1 回と数える
        self.e.handle("1:1", f"KEY\t{0x08}\t0\t{engine_mod.escape(self.app.doc)}")
        self.app.doc = self.app.doc[:-1]
        self.app.type("sa")
        self.app.key(0x0D)
        after = self.records()[1]["prev"]["after"]
        self.assertEqual(after["bs"], 2)

    def test_typing_after_commit_keeps_intact(self):
        self.app.type("ka")
        self.app.key(0x0D)
        self.app.key(0xF3)  # 英字にして、そのままアプリに打つ
        self.app.type("ab")
        self.app.key(0xF3)
        self.app.type("sa")
        self.app.key(0x0D)
        prev = self.records()[1]["prev"]
        self.assertEqual((prev["text"], prev["intact"], prev["at_end"]), ("か", True, False))

    def test_disabled_writes_nothing(self):
        self.history.enabled = lambda: False
        self.app.type("ka")
        self.app.key(0x0D)
        self.assertEqual(self.records(), [])


class LocalModelTest(unittest.TestCase):
    """手元のモデルが文脈で候補を選ぶこと。"""

    @classmethod
    def setUpClass(cls):
        if not local_lm.load():
            raise unittest.SkipTest("models/lm がない(python tools/export_lm.py で作る)")

    def test_context_picks_candidate(self):
        segs = [("あう", ["合う", "会う", "遭う", "逢う"]), ("、", ["、"])]
        p = local_lm.rerank("先週から連絡が取れずに心配していたが、来週の金曜日に駅前の喫茶店で", segs)
        self.assertEqual(max(p[0], key=p[0].get), "会う")
        self.assertAlmostEqual(sum(p[0].values()), 1.0)
        self.assertIsNone(p[1])  # 候補が1つの文節は並べ替えない

    def test_close_call_keeps_mozc_top(self):
        segs = Converter().convert(["あしたえきまえでたなかさんとあう"], True)
        p = local_lm.rerank("テスト中", segs)
        self.assertEqual(max(p[0], key=p[0].get), "明日")  # モデルだけなら「朝」
        self.assertEqual(max(p[-1], key=p[-1].get), "会う")

    def test_every_segment_is_scored(self):
        segs = [("あう", ["合う", "会う"]), ("はやい", ["早い", "速い"])]
        self.assertTrue(all(local_lm.rerank("来週の金曜日に駅前の喫茶店で", segs)))


class PipeTest(unittest.TestCase):
    """実際の名前付きパイプで、入力方式と同じやりとりができるか。"""

    def test_round_trip(self):
        if ctypes.WinDLL("kernel32").WaitNamedPipeW(win32.pipe_name(), 1):
            self.skipTest("Exner IME が動いていて、同じパイプを使っている")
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
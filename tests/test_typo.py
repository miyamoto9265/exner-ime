"""打ち間違いを直す(typo.py)と、入力の流れ(engine.py)へのつなぎ込み。"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("EXNER_HOME", tempfile.mkdtemp())  # 本物の場所に書かない

from exner import engine as engine_mod, exner_lm, typo  # noqa: E402
from exner.converter import Converter, tagger  # noqa: E402

import test_core  # noqa: E402  (FakeApp・FakeSettings・EngineTest の準備を使う)


def mozc_cost(reading, _t=[]):
    if not _t:
        _t.append(tagger())
    node, cost = _t[0].parseToNode(reading), 0
    while node:
        cost = node.cost
        node = node.next
    return cost


class DiffTest(unittest.TestCase):
    def test_diff_one(self):
        for typed, intended, want in [
            ("shigito", "shigoto", "sub:i>o"),   # 隣のキー
            ("kinoou", "kinou", "dbl:o"),        # 同じキーを 2 回
            ("arigatoiu", "arigatou", "ins:i"),  # 隣のキーを余分に
            ("watshi", "watashi", "del:a"),      # 打ち落とし
            ("arigatuo", "arigatou", "swp:uo"),  # 入れ替え
            ("kotoro", "tokoro", "swp2:kt"),     # 母音をはさんだ子音の入れ替え
            ("shigato", "shigoto", "cog:a>o"),   # 離れた母音どうし
            ("tekiru", "dekiru", "cog:t>d"),     # 清音と濁音
        ]:
            with self.subTest(typed=typed):
                self.assertEqual(typo.diff_one(typed, intended)[0], want)
        self.assertIsNone(typo.diff_one("shigoto", "shigoto"))
        self.assertIsNone(typo.diff_one("shimoto", "shigoto"))  # m と g は隣ではない
        self.assertIsNone(typo.diff_one("kaisha", "gakkou"))

    def test_letter_runs(self):
        self.assertTrue(typo.has_letter_run(typo.kana_of("pdfwo")))  # ｐｄｆ は英単語かもしれない: 直さない
        self.assertFalse(typo.has_letter_run(typo.kana_of("onegaishmasu")))  # ｓｈ は打ちかけのローマ字
        self.assertFalse(typo.has_letter_run(typo.kana_of("shigtoo")))


class ModelTest(unittest.TestCase):
    def test_candidates(self):
        m = typo.TypoModel()
        c = m.candidates("kinoou")
        self.assertEqual(c["kinou"][1], "dbl:o")
        self.assertEqual(m.candidates("arigatuo")["arigatou"][1], "swp:uo")
        self.assertEqual(m.candidates("konnichiha")["konnnichiha"][1], "nn:n")
        self.assertEqual(m.candidates("kotorode")["tokorode"][1], "swp2:kt")
        self.assertEqual(m.candidates("tekiru")["dekiru"][1], "cog:t>d")
        # 末尾に足すのは打ちかけと区別できないのでしない
        self.assertNotIn("kinooua", c)
        self.assertNotIn("kinooun", c)
        self.assertNotIn("omotteimashita", m.candidates("omottemashita"))  # い抜きは直さない

    def test_cognates_do_not_widen_the_spread(self):
        """母音や清濁の打ち違いは、指のばらつき σ の推定に入れない。"""
        m = typo.TypoModel()
        before, lp = m.describe(), m.logp("cog:t>d")
        for _ in range(5):
            self.assertTrue(m.learn("tekiru", "dekiru"))
        self.assertEqual(m.describe(), before)
        self.assertGreater(m.logp("cog:t>d"), lp)

    def test_learning_makes_it_likelier(self):
        path = os.path.join(tempfile.mkdtemp(), "typo_model.json")
        m = typo.TypoModel(path)
        m.count_keys(2000)
        before = m.logp("sub:i>o")
        for _ in range(5):
            self.assertTrue(m.learn("shigito", "shigoto"))
        self.assertGreater(m.logp("sub:i>o"), before)
        # 組そのものも覚える。次に同じ形を打ったら強く直す
        self.assertEqual(list(m.pairs), ["igito\tigoto"])
        cand = m.candidates("shigito")["shigoto"]
        self.assertGreater(cand[0], math_log(0.5))
        m.save()
        again = typo.TypoModel(path)
        self.assertEqual(again.ops, m.ops)
        self.assertEqual(again.keys, 2000)
        # 戻されたら直しにくくする
        lp = again.candidates("shigito")["shigoto"][0]
        again.reject(op=again.candidates("shigito")["shigoto"][1])
        self.assertLess(again.candidates("shigito")["shigoto"][0], lp)

    def test_learning_generalizes_over_the_keyboard(self):
        # 右隣のキーを打つ癖(o のつもりで p、a のつもりで s …)を覚えると、まだ打ち間違えていないキー(e→r)でも
        # 右隣を打ちやすいとみる(キーの座標を共有しているので、覚えたことがキーボード全体に効く)
        m = typo.TypoModel()
        before = m.sub_logp("r", "e") - m.sub_logp("w", "e")
        for ch in "aiueoknstmrhg" * 300:
            m.count_keys(ch=ch)
        for typed, intended in [("p", "o"), ("s", "a"), ("o", "i"), ("i", "u"), ("l", "k"), ("m", "n")] * 3:
            m.ops[f"sub:{typed}>{intended}"] = m.ops.get(f"sub:{typed}>{intended}", 0) + 1
        m._post = None
        self.assertGreater(m.describe()["mu"][0], 0.1)
        self.assertGreater(m.sub_logp("r", "e") - m.sub_logp("w", "e"), before + 1.0)

    def test_learn_ignores_other_edits(self):
        m = typo.TypoModel()
        self.assertFalse(m.learn("kaisha", "gakkou"))  # 別の語に打ち直した
        self.assertFalse(m.learn("kaisha", "kaisha"))
        self.assertEqual(m.ops, {})


def math_log(x):
    import math
    return math.log(x)


class CorrectorMozcTest(unittest.TestCase):
    """Exner LM なし(Mozc のコストだけ)の判定。"""

    def setUp(self):
        self.c = typo.Corrector(typo.TypoModel(), mozc_cost)

    def fix(self, raw):
        res = self.c.correct(raw, typo.kana_of(raw), use_lm=False)
        return res and res["to"]

    def test_fixes(self):
        for raw, want in [("shigtoo", "しごと"), ("arigatuo", "ありがとう"), ("kaigiwosuur", "かいぎをする"),
                          ("benkyuosuru", "べんきょうする"), ("konnichiha", "こんにちは")]:
            with self.subTest(raw=raw):
                self.assertEqual(self.fix(raw), want)

    def test_leaves_correct_input(self):
        for raw in ["watashigagakuseidesu", "omottemashita", "sugoku", "tesuto", "kyouhaiitenkidesu",
                    "yoroshikuonegaishimasu", "pdfwohiraku", "konnya"]:
            with self.subTest(raw=raw):
                self.assertIsNone(self.fix(raw))


class EngineTypoTest(unittest.TestCase):
    """入力の流れ: Space で直した変換が出る・打ったままも選べる・Esc で戻すと打ったまま変換する・BackSpace で覚える。"""
    setUpClass = classmethod(test_core.EngineTest.setUpClass.__func__)
    tearDown = test_core.EngineTest.tearDown

    def setUp(self):
        test_core.EngineTest.setUp(self)
        engine_mod.TYPO_PATH = os.path.join(tempfile.mkdtemp(), "typo_model.json")
        self.e.typo_model = typo.TypoModel(engine_mod.TYPO_PATH)
        self.e.corrector.model = self.e.typo_model

    def convert(self, keys):
        self.app.type(keys)
        self.app.key(0x20)
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))

    def test_space_fixes_and_typed_is_selectable(self):
        self.convert("shigtoo")
        self.assertEqual(self.app.comp, "仕事")
        seg = self.e.segments[0]
        self.assertEqual(seg.typed, "しｇとお")
        self.assertIn("しｇとお", seg.cands)
        view = self.e.view()
        notes = {c: n for _, c, _, _, n in view["cands"]}
        self.assertEqual(notes["仕事"], engine_mod.TYPO_NOTE)
        self.assertEqual(notes.get("しｇとお"), engine_mod.TYPED_NOTE)
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "仕事")
        self.assertEqual(self.e.learned, {})

    def test_escape_returns_to_typed_and_converts_as_typed(self):
        self.convert("kaigiwosuur")
        self.assertEqual(self.app.comp, "会議をする")
        self.app.key(0x1B)
        self.assertEqual(self.app.comp, "かいぎをすうｒ")  # 打ったままに戻る
        self.app.key(0x20)
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertNotIn("する", self.app.comp)  # この入力ではもう直さない
        self.app.key(0x1B)
        self.app.key(0x1B)

    def test_off_setting(self):
        self.e.settings["typo_correction"] = False
        self.convert("shigtoo")
        self.assertNotEqual(self.app.comp, "仕事")

    def test_picking_typed_candidate_does_not_learn(self):
        self.convert("shigtoo")
        seg = self.e.segments[0]
        i = seg.cands.index("しｇとお")
        for _ in range(i):
            self.app.key(0x20)
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "しｇとお")
        self.assertEqual(self.e.learned, {})

    def test_backspace_retype_is_learned(self):
        self.app.type("shigt")   # しｇ + 打ちかけの t
        self.app.key(0x08)
        self.app.key(0x08)       # ｇ まで消して
        self.app.type("goto")    # 打ち直した
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual(self.e.typo_model.ops, {"del:o": 1})
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "仕事")
        for _ in range(50):
            if os.path.exists(engine_mod.TYPO_PATH):
                break
            time.sleep(0.01)
        self.assertTrue(os.path.exists(engine_mod.TYPO_PATH))
        with open(engine_mod.TYPO_PATH, encoding="utf-8") as f:
            saved = f.read()
        self.assertNotIn("仕事", saved)  # 打った文章そのものは保存しない(前後の数キーだけ)


class LiveTypoTest(unittest.TestCase):
    """ライブ変換: 手が止まったら直した変換を見せ、Enter で見えているとおりに確定する。"""
    setUpClass = classmethod(test_core.EngineTest.setUpClass.__func__)
    tearDown = test_core.EngineTest.tearDown

    def setUp(self):
        test_core.LiveTest.setUp(self)
        engine_mod.TYPO_PATH = os.path.join(tempfile.mkdtemp(), "typo_model.json")
        self.e.typo_model = typo.TypoModel(engine_mod.TYPO_PATH)
        self.e.corrector.model = self.e.typo_model

    def wait_fixed(self):
        for _ in range(300):
            with self.e.lock:
                if self.e.live_fixed and self.e.live[0] == self.e.romaji.kana:
                    break
            time.sleep(0.01)
        self.app.apply(self.e.handle("1:1", "STATE"))

    def test_live_fix_and_enter(self):
        self.app.type("benkyuosuru")
        self.wait_fixed()
        self.assertEqual(self.app.comp, "勉強する")
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("勉強する", ""))

    def test_pending_romaji_is_not_fixed(self):
        # 末尾が打ちかけのローマ字(r)のうちは、まだ打っている最中なので直さない
        self.app.type("kaigiwosuur")
        time.sleep(0.3)
        self.assertFalse(self.e.live_fixed)
        self.app.key(0x1B)


@unittest.skipUnless(exner_lm.model_dir(), "Exner LM のモデルがない(環境変数 EXNER_LM で場所を指定)")
class CorrectorLMTest(unittest.TestCase):
    """Exner LM で判定する(本番と同じ)。"""

    @classmethod
    def setUpClass(cls):
        cls.lm = exner_lm.load()

    def setUp(self):
        self.c = typo.Corrector(typo.TypoModel(), mozc_cost, lambda ctx, r: self.lm.analyze(ctx, r).total)

    def fix(self, raw, ctx=""):
        res = self.c.correct(raw, typo.kana_of(raw), ctx)
        return res and res["to"]

    def test_fixes(self):
        for raw, want in [("shigtoo", "しごと"), ("arigatuo", "ありがとう"), ("toukyuoni", "とうきょうに"),
                          ("ashitahaamesesu", "あしたはあめです"), ("konnichiha", "こんにちは")]:
            with self.subTest(raw=raw):
                self.assertEqual(self.fix(raw), want)

    def test_leaves_correct_input(self):
        for raw in ["watashigagakuseidesu", "omottemashita", "moyou.", "tokidokini", "kaishanoshigoto"]:
            with self.subTest(raw=raw):
                self.assertIsNone(self.fix(raw))


if __name__ == "__main__":
    unittest.main()

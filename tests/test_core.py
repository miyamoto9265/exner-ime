import datetime
import ctypes
import os
import sys
import tempfile
import threading
import time
import unittest
from ctypes import wintypes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import engine as engine_mod, exner_lm, local_lm  # noqa: E402
win32 = __import__("exner.win32", fromlist=["win32"]) if sys.platform == "win32" else None
from exner.config import DEFAULTS, Settings  # noqa: E402
from exner import splits, symbols  # noqa: E402
from exner.converter import Converter, is_extra  # noqa: E402
from exner.romaji import is_symbols, reading_of, Romaji, to_katakana  # noqa: E402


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
                          ("wo", "を"), ("whisuki-", "うぃすきー"), ("kwa", "くぁ"), ("wan", "わん"),
                          ("10~20", "10～20"), ("a:b;", "あ：ｂ；"), ("pdf", "ｐｄｆ"), ("(kakko)", "（かっこ）"),
                          ("1.5", "1.5"), ("1,000", "1,000"), ("090-1234", "090-1234"), ("10:30", "10:30"),
                          ("12/4", "12/4"), ("a.", "あ。"), ("zhzjzkzl", "←↓↑→"), ("z.", "…")]:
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

    def test_extras_are_not_in_dictionary_candidates(self):
        # 記号・絵文字・日付は engine が差し込む(Mozc とモデルの候補には入れない)
        self.assertNotIn("←", self.c.candidates("ひだり"))
        self.assertTrue(is_extra("ひだり", "←"))
        self.assertTrue(is_extra("きょう", symbols.date_time_candidates("きょう")[0][0]))
        self.assertFalse(is_extra("きょう", "今日"))

    def test_kana_always_offered(self):
        cands = self.c.candidates("きのう")
        self.assertIn("きのう", cands)
        self.assertIn("キノウ", cands)


class SymbolsTest(unittest.TestCase):
    def arrange(self, reading, main):
        return symbols.extras(reading).arrange(main)

    def test_color_emoji_comes_before_its_plain_symbol(self):
        cands = self.arrange("はれ", ["晴れ", "はれ", "ハレ", "☀"])
        self.assertIn("☀\ufe0f", cands[:4])
        self.assertGreater(cands.index("☀"), cands.index("ハレ"))  # 白黒は後ろに残す
        self.assertEqual(len(cands), len(set(cands)))
        self.assertIn("☺\ufe0f", self.arrange("えがお", ["笑顔", "えがお", "エガオ"])[:4])
        self.assertIn("♥", self.arrange("はーと", ["ハート", "はーと"])[:5])  # 文章で記号として使うものはそのまま
        self.assertIn("©", self.arrange("ちょさくけん", ["著作権", "ちょさくけん"])[:4])

    def test_arrows_come_early(self):
        cands = self.arrange("ひだり", ["左", "ひだり", "ヒダリ", "日だり"])
        self.assertEqual(cands[:2], ["左", "←"])  # 1 位の「左」が「矢印(左)」の説明にある: 2 番目
        cands = self.arrange("やじるし", ["矢印", "やじるし", "ヤジルシ"])
        self.assertEqual(cands[:7], ["矢印", "←", "↑", "→", "↓", "⇒", "⇔"])
        self.assertEqual(symbols.extras("やじるし").notes["⇒"], "ならば")

    def test_symbols_third_for_ordinary_words(self):
        cands = self.arrange("した", ["した", "下", "舌", "シタ"])
        self.assertEqual(cands[:3], ["した", "下", "↓"])

    def test_brackets_with_width(self):
        e = symbols.extras("かっこ")
        cands = e.arrange(["括弧", "カッコ", "かっこ"])
        self.assertEqual(cands[:4], ["括弧", "（）", "()", "「」"])
        self.assertEqual((e.notes["（）"], e.notes["()"]), ("[全] 丸括弧", "[半] 丸括弧"))
        self.assertIn("カッコ", cands)

    def test_typed_symbols_offer_both_widths(self):
        for typed, want in [("～", ["～", "~", "〜"]), ("：", ["：", ":"]), ("；", ["；", ";"])]:
            cands = self.arrange(typed, [typed])
            self.assertEqual(cands[:len(want)], want, typed)

    def test_numbers(self):
        cands = self.arrange("123", ["123"])
        self.assertEqual(cands[:4], ["123", "１２３", "百二十三", "一二三"])
        self.assertIn("①", self.arrange("1", ["1"]))
        self.assertIn("1,234", self.arrange("1234", ["1234"]))
        self.assertEqual(symbols.kanji_number(120034), "十二万三十四")

    def test_ascii_width(self):
        self.assertEqual(self.arrange("ABC", ["ABC"])[:2], ["ABC", "ＡＢＣ"])

    def test_emoji_in_the_middle(self):
        main = ["猫", "ねこ", "ネコ", "根子", "ね子", "眠子", "根古"]
        cands = self.arrange("ねこ", main)
        self.assertEqual(cands[5], "🐱")
        self.assertEqual(cands[:5], main[:5])
        self.assertTrue(symbols.extras("ねこ").notes["🐱"].startswith("絵文字"))

    def test_single_kanji_at_the_end(self):
        main = ["はい", "ハイ", "履い", "杯", "肺"]
        cands = self.arrange("はい", main)
        self.assertIn("牌", cands)
        self.assertEqual(cands[:5], main)  # 辞書にもある単漢字(杯・肺)は辞書の位置のまま
        self.assertGreater(cands.index("牌"), 4)

    def test_pinned_first(self):
        self.assertEqual(symbols.extras("ひだり").arrange(["左", "ひだり"], pinned="←")[:2], ["←", "左"])

    def test_date_and_time_candidates(self):
        now = datetime.datetime(2026, 10, 30, 22, 5)
        dt = lambda r, n=now: [t for t, _ in symbols.date_time_candidates(r, n)]  # noqa: E731
        self.assertEqual(dt("きょう")[0], "2026年10月30日(金)")
        self.assertIn("令和8年10月30日", dt("きょう"))
        self.assertEqual(dt("あした")[0], "2026年10月31日(土)")
        self.assertEqual(dt("きのう")[1], "2026/10/29")
        self.assertEqual(dt("いま"), ["22:05", "午後10時5分"])
        self.assertEqual(dt("いま", datetime.datetime(2026, 1, 1, 0, 0))[1], "午前0時0分")
        self.assertEqual(dt("てすと"), [])
        cands = symbols.extras("きょう", now).arrange(["今日", "京", "きょう"])
        self.assertEqual(cands[:3], ["今日", "京", "2026年10月30日(金)"])


# JIS 配列の記号のキー(テストはこの配列で行う)
JIS = {(0xBA, False): ":", (0xBA, True): "*", (0xBB, False): ";", (0xBB, True): "+", (0xBC, False): ",",
       (0xBD, False): "-", (0xBE, False): ".", (0xBF, False): "/", (0xBF, True): "?", (0xDE, True): "~",
       (0x31, True): "!", (0x38, True): "(", (0x39, True): ")", (0xDB, False): "[", (0xDD, False): "]"}
KEYS = {c: k for k, c in JIS.items()}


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
            if c in KEYS:
                vk, shift = KEYS[c]
                self.key(vk, engine_mod.SHIFT if shift else 0)
            else:
                self.key(0x20 if c == " " else ord(c.upper()))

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
        self.saved = local_lm.rerank, local_lm.loading, engine_mod.key_char
        local_lm.rerank = lambda ctx, segs: [None] * len(segs)
        local_lm.loading = lambda: False
        engine_mod.key_char = lambda vk, shift: JIS.get((vk, shift))
        engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
        engine_mod.USER_WORDS_PATH = os.path.join(tempfile.mkdtemp(), "user_words.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        self.pushed = []
        self.e = engine_mod.Engine(self.converter, settings, lambda what: None, self.pushed.append)
        self.app = FakeApp(self.e)

    def tearDown(self):
        local_lm.rerank, local_lm.loading, engine_mod.key_char = self.saved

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

    def test_f7_shows_katakana_without_committing(self):
        self.app.type("kon")
        self.app.key(0x76)  # F7
        self.assertEqual((self.app.doc, self.app.comp), ("", "コン"))  # 打ちかけの n も ン にする
        self.assertIsNone(self.e.view())
        self.app.key(0x75)  # F6 でひらがなに戻る
        self.assertEqual((self.app.doc, self.app.comp), ("", "こん"))
        self.app.key(0x76)
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("コン", ""))
        self.assertEqual(self.e.commit_info["1:1"]["kind"], "katakana")

    def test_f7_then_typing_commits_and_continues(self):
        self.app.type("tesuto")
        self.app.key(0x76)
        self.app.type("ka")
        self.assertEqual((self.app.doc, self.app.comp), ("テスト", "か"))

    def test_f7_escape_and_space(self):
        self.app.type("tesuto")
        self.app.key(0x76)
        self.app.key(0x1B)  # Esc でひらがなの入力に戻る(消さない)
        self.assertEqual((self.app.doc, self.app.comp), ("", "てすと"))
        self.app.type("no")
        self.assertEqual(self.app.comp, "てすとの")
        self.app.key(0x76)
        self.app.key(0x20)  # Space でふつうの変換
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertIsNotNone(self.e.view())
        self.app.key(0x0D)
        self.assertEqual(self.app.comp, "")
        self.assertTrue(self.app.doc)

    def test_f8_f9_f10_while_typing(self):
        self.app.type("pushshita")
        self.assertEqual(self.app.comp, "ぷｓｈした")
        self.app.key(0x79)  # F10: 打ったキー列のまま半角英字
        self.assertEqual(self.app.comp, "pushshita")
        self.app.key(0x79)  # もう一度押すと大文字、さらに先頭だけ大文字、そして元に戻る
        self.assertEqual(self.app.comp, "PUSHSHITA")
        self.app.key(0x79)
        self.assertEqual(self.app.comp, "Pushshita")
        self.app.key(0x79)
        self.assertEqual(self.app.comp, "pushshita")
        self.app.key(0x78)  # F9: 全角英字(入力中は AI の切り替えではない)
        self.assertEqual(self.app.comp, "ｐｕｓｈｓｈｉｔａ")
        self.assertTrue(self.e.ai_enabled is False)
        self.app.key(0x77)  # F8: 半角カタカナ
        self.assertEqual(self.app.comp, "ﾌﾟshｼﾀ")  # 英字も半角
        self.app.key(0x79)
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("pushshita", ""))

    def test_f10_after_backspace_and_escape(self):
        self.app.type("shasinn")
        self.app.key(0x08)  # ん を消す
        self.app.key(0x79)
        self.assertEqual(self.app.comp, "shasi")  # 打ったとおり
        self.app.key(0x1B)
        self.app.key(0x20)  # 変換して Esc で戻っても、打ったキー列は残る
        self.app.wait()
        self.app.key(0x1B)
        self.app.key(0x79)
        self.assertEqual(self.app.comp, "shasi")

    def test_f9_passes_through_when_not_typing(self):
        before = self.e.ai_enabled
        self.assertFalse(self.app.key(0x78))  # 未入力時の F9 はアプリへ素通しし、AI 設定を勝手に切り替えない
        self.assertEqual(self.e.ai_enabled, before)
        self.assertEqual(self.app.doc, "")

    def test_f10_on_segment_while_converting(self):
        self.app.type("tesuto")
        self.app.key(0x20)
        self.app.wait()
        self.app.key(0x79)
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "tesuto")
        self.app.key(0x79)
        self.assertEqual(self.e.segments[0].text, "TESUTO")
        self.app.key(0x77)
        self.assertEqual(self.e.segments[0].text, "ﾃｽﾄ")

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

    def test_ctrl_and_caps_lock_pass_through(self):
        self.assertFalse(self.app.key(ord("C"), engine_mod.CTRL))
        self.assertFalse(self.app.key(ord("A"), engine_mod.CAPS))  # Caps Lock の大文字はそのまま
        self.assertFalse(self.app.key(0x61))  # テンキーの 1 もそのまま

    def shift_tap(self):
        self.app.key(0x10, engine_mod.SHIFT)  # Shift を押して、ほかのキーを押さずに離す

    def test_word_started_with_capital_is_composed(self):
        # 打ち始めの大文字も入力に入れ、続く小文字もかなにしない(Push)。Google 日本語入力と同じ
        self.app.key(ord("P"), engine_mod.SHIFT)
        self.app.type("ush")
        self.assertEqual((self.app.doc, self.app.comp), ("", "Push"))
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("Push", ""))
        self.app.type("ka")
        self.assertEqual(self.app.comp, "か")

    def test_shift_tap_ends_english_word(self):
        self.app.key(ord("P"), engine_mod.SHIFT)
        self.app.type("ush")
        self.shift_tap()
        self.app.type("shita")
        self.assertEqual(self.app.comp, "Pushした")

    def test_capital_inside_kana_starts_english_word(self):
        # きのう のあとに Shift+P で始めた語は、続く小文字もローマ字にしない
        self.app.type("kinou")
        self.app.key(ord("P"), engine_mod.SHIFT)
        self.app.type("ush")
        self.assertEqual(self.app.comp, "きのうPush")
        self.shift_tap()  # かなに戻る
        self.app.type("shita")
        self.assertEqual(self.app.comp, "きのうPushした")
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "きのうPushした")
        self.app.type("ka")  # 確定したら次はかなから
        self.assertEqual(self.app.comp, "か")

    def test_shift_tap_in_kana_does_nothing(self):
        self.app.type("kinou")
        self.shift_tap()
        self.app.type("no")
        self.assertEqual(self.app.comp, "きのうの")

    def test_lowercase_after_capitals_is_kana(self):
        # 大文字を 2 つ以上続けたあとの小文字はかな(IMEの)。Google 日本語入力と同じ
        for before in ("", "kinou"):
            self.app.type(before)
            for c in "IME":
                self.app.key(ord(c), engine_mod.SHIFT)
            self.app.type("no")
            self.assertEqual(self.app.comp, "きのうIMEの" if before else "IMEの")
            self.app.key(0x1B)

    def test_inner_capital_keeps_english(self):
        self.app.type("kinou")
        for c in "GitHub":
            self.app.key(ord(c.upper()), engine_mod.SHIFT if c.isupper() else 0)
        self.assertEqual(self.app.comp, "きのうGitHub")

    def test_shift_with_letter_is_not_a_tap(self):
        self.app.type("kinou")
        self.app.key(0x10, engine_mod.SHIFT)
        self.app.key(ord("P"), engine_mod.SHIFT)  # Shift を押したまま P
        self.app.type("ush")
        self.assertEqual(self.app.comp, "きのうPush")

    def test_english_word_converts_with_kana(self):
        self.app.type("kinou")
        self.app.key(ord("P"), engine_mod.SHIFT)
        self.app.type("ush")
        self.shift_tap()
        self.app.type("shita")
        self.app.key(0x20)
        self.app.wait()
        self.assertIn("Push", self.app.comp)
        self.assertNotIn("ぷ", self.app.comp)

    def test_capital_inside_kana_stays_half_width(self):
        self.app.type("tesuto")
        self.app.key(ord("A"), engine_mod.SHIFT)
        self.assertEqual(self.app.comp, "てすとA")

    def test_typed_romaji_is_shown_full_width(self):
        # 打ちかけのローマ字は、確定したときと同じ全角で見せる(にゅうりょくちゅうのy → ｙ)
        self.app.type("nyuuryokuy")
        self.assertEqual(self.app.comp, "にゅうりょくｙ")
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "にゅうりょくｙ")
        self.app.type("pdf")
        self.assertEqual(self.app.comp, "ｐｄｆ")

    def test_digits_and_symbols_are_composed(self):
        self.app.type("10~20")
        self.assertEqual(self.app.comp, "10～20")
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "10～20")
        self.app.type(":")
        self.assertEqual(self.app.comp, "：")

    def test_fullwidth_digits_are_offered(self):
        self.app.type("123 ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "123")
        self.app.key(0x20)
        self.assertEqual(self.app.comp, "１２３")
        view = self.e.view()
        self.assertEqual(view["cands"][1][4], "[全] 数字")

    def test_learned_symbol_comes_first(self):
        self.e.learned = {"ひだり": {"←": 2}}
        seg = engine_mod.Segment("ひだり", ["左", "ひだり"])
        self.e.apply_learning(seg)
        self.assertEqual(seg.text, "←")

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

    def convert_pick(self, romaji, target):
        """変換して target を選んで確定する(文節は 1 つの読みで)。"""
        self.app.type(romaji)
        self.app.key(0x20)
        self.app.wait()
        for _ in range(40):
            if self.e.segments[0].text == target:
                break
            self.app.key(0x28)
        self.assertEqual(self.e.segments[0].text, target)
        self.app.key(0x0D)

    def backspace(self, n, how="test"):
        """アプリにそのまま届く BackSpace。how: test(TEST だけ)、key(KEY だけ。Chrome・Electron)、both(両方)。"""
        for _ in range(n):
            if how in ("test", "both"):
                self.assertEqual(self.e.handle("1:1", f"TEST\t{0x08}\t0"), "0")
            if how in ("key", "both"):
                self.e.handle("1:1", f"KEY\t{0x08}\t0\t{engine_mod.escape(self.app.doc)}")  # 消す前の文章が届く
            self.app.doc = self.app.doc[:-1]

    def test_assembled_word_key_only_backspace(self):
        self.assemble_tai_shi("key")
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembled_word_test_and_key_backspace(self):
        self.assemble_tai_shi("both")
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembled_by_replacing_last_kanji_key_only(self):
        # 小脳各→小脳、核 → しょうのうかく で 小脳核
        self.app.type("syounoukaku")
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual([s.text for s in self.e.segments], ["小脳", "各"])
        self.app.key(0x0D)
        self.backspace(1, "key")
        self.convert_pick("kaku", "核")
        self.app.type("a")  # 次の入力を確定したところで、前の確定のあとに消したかが分かる
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "小脳核あ")
        self.assertEqual(self.e.user_words.lookup("しょうのうかく"), [("小脳核", 1)])

    def test_pieces_of_assembled_word_are_not_learned(self):
        # 小脳核 を作るために かく→核 を選んだのは部品なので、ふだんの かく の変換としては覚えない
        # (覚えると こういう→稿いう のように、ほかの文で部品の漢字が先頭に出る)
        self.e.learned["かく"] = {"各": 1}
        self.app.type("syounoukaku")
        self.app.key(0x20)
        self.app.wait()
        self.app.key(0x0D)
        self.backspace(1, "key")
        self.convert_pick("kaku", "核")
        self.assertEqual(self.e.learned["かく"], {"各": 1, "核": 1})  # 確定したときはふつうに覚える
        self.app.type("a")
        self.app.key(0x0D)
        self.assertEqual(self.e.user_words.lookup("しょうのうかく"), [("小脳核", 1)])
        self.assertEqual(self.e.learned["かく"], {"各": 1})  # 組み立てが分かったら元に戻す

    def test_assembled_a_pieces_are_not_learned(self):
        self.assemble_tai_shi("test")
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])
        for r in ("たいし", "たいじ", "しぼう"):
            self.assertNotIn(r, self.e.learned)

    def test_assembled_after_kana_commit_and_aborted_typing(self):
        # たいし をかなで確定、空白、打ちかけて消す、BackSpace で全部消す、胎児→胎、脂肪→胎脂
        self.app.type("taisi")
        self.app.key(0x0D)
        self.app.doc += " "
        self.app.type("tai")
        self.app.key(0x08)
        self.app.key(0x08)
        self.backspace(4, "key")
        self.convert_pick("taiji", "胎児")
        self.backspace(1, "key")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("ga")
        self.app.key(0x0D)
        self.app.type("a")
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "胎脂があ")
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembled_word_survives_deleting_it_to_try(self):
        # 組み上げる → 打ちかけてやめる → 組み上げた語を消す → たいし で出るか試す
        self.convert_pick("taisi", "対し")
        self.backspace(2, "key")
        self.convert_pick("taiji", "胎児")
        self.backspace(1, "key")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("a")
        self.app.key(0x08)
        self.backspace(2, "key")
        self.app.type("taisi")  # すぐに試しても出る
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])
        self.assertEqual(self.e.segments[0].cands[1], "胎脂")
        self.app.key(0x1B)
        self.app.key(0x1B)

    def test_assembled_word_shows_when_tried_right_away(self):
        self.convert_pick("taisi", "対し")
        self.backspace(2, "key")
        self.convert_pick("taiji", "胎児")
        self.backspace(1, "key")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("taisi")  # 組み上げてすぐ たいし を変換
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual(self.e.segments[0].cands[1], "胎脂")

    def test_assembled_then_deleted_whole_before_trying(self):
        # 脂肪→脂 で止めて確かめ、胎脂 ごと全部消してから たいし を試す
        self.convert_pick("taisi", "対し")
        self.backspace(2, "key")
        self.convert_pick("taiji", "胎児")
        self.backspace(1, "key")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        time.sleep(engine_mod.BS_PAUSE + 0.1)
        self.backspace(3, "key")
        self.assertEqual(self.app.doc, "")
        self.app.type("taisi")
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual(self.e.segments[0].cands[1], "胎脂")

    def assemble_tai_shi(self, how):
        self.convert_pick("taisi", "対し")
        self.backspace(2, how)
        self.convert_pick("taiji", "胎児")
        self.backspace(1, how)
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, how)
        self.app.type("ga")
        self.app.key(0x0D)
        self.app.type("a")  # 次の入力を確定したところで、組み立てが終わったと分かる
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "胎脂があ")

    def test_assembled_word_is_registered_when_the_hands_stop(self):
        # 胎脂 まで組み立てて手を止めたら、次の入力を待たずに登録して知らせる
        seen = []
        self.e.on_word = lambda r, w: seen.append((r, w))
        for how in ("key", "test"):
            self.e.user_words.data = {}
            seen.clear()
            self.convert_pick("taisi", "対し")
            self.backspace(2, how)
            self.convert_pick("taiji", "胎児")
            self.backspace(1, how)
            self.convert_pick("sibou", "脂肪")
            time.sleep(engine_mod.READY_COMMIT + 0.2)  # 胎脂肪 で考えていても、まだ登録しない
            self.assertEqual(seen, [])
            self.backspace(1, how)
            self.assertEqual(seen, [])
            time.sleep(engine_mod.READY_BS + 0.2)
            self.assertEqual(seen, [("たいし", "胎脂")])
            self.app.type("ga")
            self.app.key(0x0D)
            self.app.type("a")
            self.app.key(0x0D)
            self.assertEqual(seen, [("たいし", "胎脂")])  # あとからもう一度は登録しない
            self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembled_word_is_registered_when_the_next_input_starts(self):
        # 手を止めずに次を打ち始めたら、その最初のキーで登録して知らせる(次の確定まで待たない)
        seen = []
        self.e.on_word = lambda r, w: seen.append((r, w))
        for how in ("key", "test"):
            self.e.user_words.data = {}
            seen.clear()
            self.convert_pick("taisi", "対し")
            self.backspace(2, how)
            self.convert_pick("taiji", "胎児")
            self.backspace(1, how)
            self.convert_pick("sibou", "脂肪")
            self.backspace(1, how)
            self.assertEqual(seen, [])
            self.app.type("g")
            self.assertEqual(seen, [("たいし", "胎脂")])
            self.app.type("a")
            self.app.key(0x0D)
            self.app.type("a")
            self.app.key(0x0D)
            self.assertEqual(seen, [("たいし", "胎脂")])
            self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembling_again_after_giving_up_halfway(self):
        # 胎 まで作ってやめ、同じ場所でもう一度 たいし を消すところから始めても登録する
        for again in (0x08, 0x1B, None):  # Space で変換して BackSpace・Esc で消す / 確定してから消す
            with self.subTest(again=again):
                self.e.user_words.data = {}
                self.convert_pick("taisi", "対し")
                self.backspace(2)
                self.convert_pick("taiji", "胎児")
                self.backspace(1)
                if again is None:
                    self.convert_pick("taisi", "対し")
                    self.backspace(2)
                else:
                    self.app.type("taisi")
                    self.app.key(0x20)
                    self.app.wait()
                    while self.e.composing():
                        self.app.key(again)
                self.convert_pick("taiji", "胎児")
                self.backspace(1)
                self.convert_pick("sibou", "脂肪")
                self.backspace(1)
                self.app.type("g")
                self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])
                self.app.key(0x1B)

    def test_assembled_word_when_the_app_reports_text_late(self):
        # カーソルの前の文章を何打鍵か遅れて渡してくるアプリ(macOS の Chrome など)でも登録する
        for late in range(5):
            for before in ("", "本文"):
                with self.subTest(late=late, before=before):
                    self.e.user_words.data = {}
                    self.app.doc, docs = before, [before] * (late + 1)
                    handle = self.e.handle

                    def send(client, line):
                        p = line.split("\t")
                        if p[0] == "KEY":
                            docs.append(self.app.doc)
                            p[3] = engine_mod.escape(docs[-1 - late])
                        return handle(client, "\t".join(p))
                    self.e.handle = send
                    try:
                        self.assemble_tai_shi_only()
                    finally:
                        self.e.handle = handle
                    self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_moving_the_cursor_ends_the_assembly(self):
        # 児 を消したあと、別の行へカーソルを動かして打った: 組み立てとはみなさない
        self.app.doc = "一行目の文章です"
        self.convert_pick("taisi", "対し")
        self.backspace(2, "key")
        self.convert_pick("taiji", "胎児")
        self.backspace(1, "key")
        self.app.doc = "まったく別の行に書いた文"
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("g")
        self.app.key(0x1B)
        self.assertEqual(self.e.user_words.lookup("たいし"), [])

    def assemble_tai_shi_only(self):
        self.convert_pick("taisi", "対し")
        self.backspace(2, "key")
        self.convert_pick("taiji", "胎児")
        self.backspace(1, "key")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("g")
        self.app.key(0x1B)

    def test_loose_reading_is_registered_early(self):
        # 部品の読みが元の読みとずれる組み立て(し＋は で しよう)も、手が止まるか次を打ち始めたところで登録する
        seen = []
        self.e.on_word = lambda r, w: seen.append((r, w))
        for paused in (True, False):
            self.e.user_words.data = {}
            seen.clear()
            self.convert_pick("siyou", "使用")
            self.backspace(2)
            self.convert_pick("sikaku", "視覚")
            self.backspace(1)
            self.convert_pick("happa", "葉っぱ")
            self.backspace(2)
            self.assertEqual(seen, [])
            if paused:
                time.sleep(engine_mod.READY_BS + 0.2)
                self.assertEqual(seen, [("しよう", "視葉")])
                self.backspace(2)  # 組み立てた語を消して、出るか試す
                self.app.type("siyou")
            else:
                self.app.type("s")
                self.assertEqual(seen, [("しよう", "視葉")])
                self.app.type("iyou")
            self.app.key(0x20)
            self.app.wait()
            self.assertIn("視葉", self.e.segments[0].cands)
            self.assertEqual(seen, [("しよう", "視葉")])
            self.assertEqual(self.e.user_words.lookup("しよう"), [("視葉", 1)])  # 二重には数えない
            self.app.key(0x0D)

    def test_assembled_word_is_registered(self):
        # たいし→対し を消す、胎児→胎、脂肪→脂 と組み立てると、たいし で 胎脂 が出る(1 回目は 2 番目)
        self.convert_pick("taisi", "対し")
        self.backspace(2)
        self.convert_pick("taiji", "胎児")
        self.backspace(1)
        self.convert_pick("sibou", "脂肪")
        self.backspace(1)
        self.app.type("ga")
        self.app.key(0x0D)
        self.app.type("a")  # 次の入力を確定したところで、組み立てが終わったと分かる
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "胎脂があ")
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])
        self.app.type("taisi")
        self.app.key(0x20)
        self.app.wait()
        seg = self.e.segments[0]
        self.assertEqual(seg.cands[1], "胎脂")
        self.assertEqual(seg.note("胎脂"), "自動登録")
        self.app.key(0x28)  # 2 番目を選んで確定: 次からは先頭
        self.app.key(0x0D)
        # 使った回数は別のスレッド(4 本ある)で足すので、足し終わるまで待つ。空の仕事を 1 つ待つだけでは
        # ほかのスレッドがまだ足していないことがあった
        for _ in range(200):
            if self.e.user_words.lookup("たいし") == [("胎脂", 2)]:
                break
            time.sleep(0.01)
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 2)])
        self.app.type("taisi")
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual(self.e.segments[0].cands[0], "胎脂")

    def test_user_word_stays_back_where_the_top_is_kana(self):
        # 「しようか」を辞書・AI がかなのまま(動詞)と読むところでは、登録した 視葉 を前に出さない
        self.e.user_words.add("しよう", "視葉", n=2)
        self.app.type("siyouka")
        self.app.key(0x20)
        self.app.wait()
        seg = self.e.segments[0]
        self.assertEqual(seg.cands[0], "しようか")
        self.assertEqual(seg.cands[-1], "視葉か")
        self.app.key(0x1B)
        self.app.key(0x1B)
        self.app.type("siyou")  # 漢字を当てるところでは先頭
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual(self.e.segments[0].cands[0], "視葉")

    def test_user_word_not_sent_back_by_gpt2_rerank(self):
        # GPT-2 の並べ替えは登録した語を見ていないので、点が無くても後ろへ回さない(Exner LM のときだけ後ろへ)
        for saw, last in ((False, False), (True, True)):
            seg = engine_mod.Segment("たいし", ["大使", "大師", "胎脂"])
            seg.user = ("胎脂", 1, "たいし", "胎脂", "手動登録")
            seg.ai_saw_user = saw
            self.e.apply_ai(seg, {"大使": 0.6, "大師": 0.4})
            self.assertEqual(seg.cands[-1] == "胎脂", last, saw)
            if not saw:
                self.assertEqual(seg.cands[1], "胎脂")

    def test_assembled_word_with_particle_and_switch(self):
        self.e.user_words.add("たいし", "胎脂", n=2)
        self.app.type("taisiga")
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual([s.text for s in self.e.segments], ["胎脂が"])
        self.app.key(0x1B)
        self.app.key(0x1B)
        self.e.settings["user_words_auto"] = False
        self.e.on_assembled("てすと", "手素")
        self.assertEqual(self.e.user_words.lookup("てすと"), [])

    def test_assembled_word_notifies_once(self):
        # 自動ユーザー辞書登録で新しい語を覚えたときだけ画面に知らせる(2 回目からは回数を足すだけ)
        seen = []
        self.e.on_word = lambda r, w: seen.append((r, w))
        self.e.on_assembled("しよう", "視葉")
        self.e.on_assembled("しよう", "視葉")
        self.assertEqual(seen, [("しよう", "視葉")])
        self.e.settings["user_words_auto"] = False
        self.e.on_assembled("てすと", "手素")
        self.assertEqual(seen, [("しよう", "視葉")])

    def test_assembled_after_partial_kana_rewrite(self):
        # たいし を変換 → かなに戻して「し」だけ消し、「たい」を残して「たいじ→胎児」にする操作でも「たいし」を覚える
        self.app.type("taisi")
        self.app.key(0x20)
        self.app.wait()
        self.app.key(0x08)  # 変換をやめてかな「たいし」に戻る
        self.app.key(0x08)  # 「し」だけ消して「たい」を残す
        self.app.type("ji")
        self.app.key(0x20)
        self.app.wait()
        while self.e.segments[0].text != "胎児":
            self.app.key(0x28)
        self.app.key(0x0D)
        self.backspace(1, "key")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("ga")
        self.app.key(0x0D)
        self.app.type("a")
        self.app.key(0x0D)
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembled_by_untouched_split_commits(self):
        # たいし→対し を消したあと、たい→胎(BS なし) + しぼう→脂肪→脂 で組み立てる
        self.convert_pick("taisi", "対し")
        self.backspace(2, "key")
        self.convert_pick("tai", "胎")
        self.convert_pick("sibou", "脂肪")
        self.backspace(1, "key")
        self.app.type("ga")
        self.app.key(0x0D)
        self.app.type("a")
        self.app.key(0x0D)
        self.assertEqual(self.e.user_words.lookup("たいし"), [("胎脂", 1)])

    def test_assembled_inside_single_conversion_without_polluting_learned(self):
        # しょうのうかく が 小脳|各 の 2 文節になった状態で 2 文節目を 核 に選び直して確定すると、
        # 小脳核 を自動登録し、部品の かく→核 はふだんの学習辞書に入れない
        self.app.type("syounoukaku")
        self.app.key(0x20)
        self.app.wait()
        self.assertEqual([s.text for s in self.e.segments], ["小脳", "各"])
        self.app.key(0x27)  # 2 文節目へ
        while self.e.segments[1].text != "核":
            self.app.key(0x28)
        self.app.key(0x0D)
        self.assertEqual(self.e.user_words.lookup("しょうのうかく"), [("小脳核", 1)])
        self.assertNotIn("かく", self.e.learned)

    def test_assembled_survives_focus_right_after_commit(self):
        # アプリのサジェスト欄などで確定の直後に FOCUS が届いても、続く BackSpace を数えて登録する
        self.app.type("syounoukaku")
        self.app.key(0x20)
        self.app.wait()
        self.app.key(0x0D)
        self.e.handle("1:1", "FOCUS")
        self.backspace(1, "key")
        self.convert_pick("kaku", "核")
        self.app.type("a")
        self.app.key(0x0D)
        self.assertEqual(self.e.user_words.lookup("しょうのうかく"), [("小脳核", 1)])

    def test_exner_lm_bunsetsu_merge_and_context_hold(self):
        # Exner LM の 1 位道筋が 第|一|項 に分かれても、登録語「第一稿」があれば 1 文節にまとめる。
        # 単語単体では n=2 で先頭に出し、文脈で別候補がはっきり優位なときは AI の 1 位を優先する
        from exner.exner_lm import Analysis
        edges = [(0, 2, "第", 0), (2, 4, "一", 3500), (4, 6, "項", 2200), (4, 6, "稿", 5700),
                 (0, 6, "第一稿", 5000), (6, 7, "を", 1000)]
        scores = [8.0, 0.0, 6.0, 1.0, 4.0, 2.0]
        an = Analysis("だいいっこうを", edges, scores)
        self.assertEqual(an.bunsetsu(), [(0, 2), (2, 4), (4, 7)])
        self.assertEqual(an.bunsetsu([("だいいっこう", "第一稿")]), [(0, 7)])
        # 別語の途中(きたいした の たいし)は切らない
        an2 = Analysis("きたいした", [(0, 3, "期待", 3000), (3, 5, "した", 1000), (1, 4, "胎脂", 1700)], [5.0, 3.0, 1.0])
        self.assertEqual(an2.bunsetsu([("たいし", "胎脂")]), [(0, 3), (3, 5)])

        seg = engine_mod.Segment("さいこう", ["最高", "再校"])
        seg.user = ("再校", 2, "さいこう", "再校", "手動登録")
        seg.ai_saw_user = True
        seg.has_context = False
        self.e.apply_ai(seg, {"最高": 0.85, "再校": 0.15})
        self.assertEqual(seg.cands[0], "再校")  # 単体変換では登録語(n>=2)が先頭

        seg_ctx = engine_mod.Segment("さいこう", ["最高", "再校"])
        seg_ctx.user = ("再校", 2, "さいこう", "再校", "手動登録")
        seg_ctx.ai_saw_user = True
        seg_ctx.has_context = True
        self.e.apply_ai(seg_ctx, {"最高": 0.85, "再校": 0.15})
        self.assertEqual(seg_ctx.cands[:2], ["最高", "再校"])  # 別語の強い文脈では AI の 1 位を尊重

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
        seg = engine_mod.Segment("てすとよう", [f"候補{i}" for i in range(12)])
        self.e.segments, self.e.focus = [seg], 0
        self.e.romaji.kana = "てすとよう"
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

    def test_learned_homophone_yields_to_confident_kana_but_variant_stays(self):
        # 別品詞の同音漢字(どう→同、しよう→使用)を覚えていても、AI が確信を持ってかなを 1 位にする文脈では 2 番手に控える
        self.e.learned = {"どう": {"同": 2}, "しよう": {"使用": 2}, "おいしい": {"美味しい": 2}, "きれい": {"綺麗": 2}, "わりと": {"割りと": 2}}
        seg = engine_mod.Segment("どう", ["どう", "同", "道"])
        self.e.apply_learning(seg)
        engine_mod.Engine.apply_ai(seg, {"どう": 0.999, "同": 0.001})
        self.assertEqual(seg.cands[:2], ["どう", "同"])
        # 漢字が合う文脈(AI がかなに確信を持っていない)では覚えた漢字が先頭のまま
        seg = engine_mod.Segment("どう", ["道", "同", "どう"])
        self.e.apply_learning(seg)
        engine_mod.Engine.apply_ai(seg, {"道": 0.55, "同": 0.25, "どう": 0.20})
        self.assertEqual(seg.cands[0], "同")
        # 同じ語の表記違い(おいしい→美味しい、きれい→綺麗、わりと→割りと)は AI がかな推しでも覚えた漢字を先頭に残す
        for r, kana, kanji in (("おいしい", "おいしい", "美味しい"), ("きれい", "きれい", "綺麗"), ("わりと", "わりと", "割りと")):
            seg = engine_mod.Segment(r, [kana, kanji])
            self.e.apply_learning(seg)
            engine_mod.Engine.apply_ai(seg, {kana: 0.98, kanji: 0.02})
            self.assertEqual(seg.cands[0], kanji)

    def test_repeated_override_of_held_back_kanji_unlocks_and_kana_accept_cools_down(self):
        self.e.settings["ai_enabled"] = True

        def make(reading, cands, probs):
            return self.e.make_segments({"cands": [(reading, cands)], "ai": [probs], "engine": "exner-lm"})[0]

        # 1) たまに実質名詞の「物」を直すが、普段は 1 位の「もの」をそのまま確定する人: 減衰して暴発しない
        self.e.learned = {"もの": {"物": 2}}
        seg = make("もの", ["もの", "物"], {"もの": 0.95, "物": 0.05})
        self.assertEqual(seg.cands[:2], ["もの", "物"])
        seg.idx, seg.touched = 1, True
        self.e.segments, self.e.focus = [seg], 0
        self.e.commit()  # 1 回押し切る → force=1
        self.assertEqual(self.e.forced.get("もの"), {"物": 1})
        seg = make("もの", ["もの", "物"], {"もの": 0.95, "物": 0.05})
        self.assertEqual(seg.cands[:2], ["もの", "物"])
        self.e.segments, self.e.focus = [seg], 0
        self.e.commit()  # 1 位の「もの」を無修正で確定 → force が 0 に冷える
        self.assertNotIn("もの", self.e.forced)

        # 2) かな文脈でも「為」を好んで毎回選び直す人: 2 回押し切ったところで 1 位に解禁され、保存・再読込しても維持
        self.e.learned = {"ため": {"為": 2}}
        for expected_first in ("ため", "ため"):
            seg = make("ため", ["ため", "為"], {"ため": 0.999, "為": 0.001})
            self.assertEqual(seg.cands[0], expected_first)
            seg.idx, seg.touched = 1, True
            self.e.segments, self.e.focus = [seg], 0
            self.e.commit()
        seg = make("ため", ["ため", "為"], {"ため": 0.999, "為": 0.001})
        self.assertEqual(seg.cands[:2], ["為", "ため"])
        self.e.save_learned()
        reloaded = engine_mod.Engine(self.converter, self.e.settings, lambda what: None)
        self.assertEqual(reloaded.learned, {"ため": {"為": 4}})
        rseg = reloaded.make_segments({"cands": [("ため", ["ため", "為"])], "ai": [{"ため": 0.999, "為": 0.001}], "engine": "exner-lm"})[0]
        self.assertEqual(rseg.cands[:2], ["為", "ため"])

        # 3) 組み立て部品の取り消し(forget_pieces)と、かなの再選択による即解除
        seg = make("こと", ["こと", "事"], {"こと": 0.95, "事": 0.05})
        self.e.learned["こと"] = {"事": 2}
        seg = make("こと", ["こと", "事"], {"こと": 0.95, "事": 0.05})
        seg.idx, seg.touched = 1, True
        self.e.segments, self.e.focus = [seg], 0
        self.e.commit()
        undo = self.e.commit_info[None]["learned"] if None in self.e.commit_info else [("こと", {"事": 2}, None)]
        self.e.forget_pieces(undo)
        self.assertNotIn("こと", self.e.forced)

        seg = make("ため", ["ため", "為"], {"ため": 0.999, "為": 0.001})
        seg.idx, seg.touched = 1, True  # 2 位の「ため」を選び直す
        self.e.segments, self.e.focus = [seg], 0
        self.e.commit()
        self.assertNotIn("ため", self.e.forced)
        self.assertEqual(make("ため", ["ため", "為"], {"ため": 0.999, "為": 0.001}).cands[0], "ため")

    def test_shift_space_prev_cand_and_ctrl_slash_split_switch(self):
        """変換中の Shift+Space は標準の「前の候補」、Ctrl+/ で近くの別の区切り案を順に出して元に戻る。"""
        self.app.type("au ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        c0, c1 = self.e.segments[0].cands[0], self.e.segments[0].cands[1]
        self.app.key(0x20)  # Space -> 2 番目
        self.assertEqual(self.e.segments[0].text, c1)
        self.app.key(0x20, engine_mod.SHIFT)  # Shift+Space -> 1 番目に戻る
        self.assertEqual(self.e.segments[0].text, c0)
        self.e.reset()
        self.app.comp = ""

        self.app.type("kyouhaishaniiku ")
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        orig = ([s.reading for s in self.e.segments], self.app.comp)
        self.assertEqual(orig[0], ["きょうは", "いしゃに", "いく"])
        seen = []
        for _ in range(10):
            self.app.key(0xBF, engine_mod.CTRL)  # Ctrl+/
            self.app.wait()
            self.app.apply(self.e.handle("1:1", "STATE"))
            got = ([s.reading for s in self.e.segments], self.app.comp)
            if got == orig:
                break
            seen.append(got)
        self.assertEqual(got, orig)  # 元に戻る
        self.assertIn((["きょう", "はいしゃに", "いく"], "今日歯医者にいく"), seen)
        self.assertEqual(len({c for _, c in seen}), len(seen))  # 同じ変換になる案は出さない
        self.assertLessEqual(len(seen), 4)
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, orig[1])

    def test_volitional_glues_in_converter_segment(self):
        # かなの意志形(しよ+う)は前の語にくっつけて「確認しよう」にし、漢字の「使用」はくっつけない
        self.assertEqual(self.converter.segment("かくにんしよう"), ["かくにんしよう"])
        self.assertEqual(self.converter.convert(["かくにんしよう"])[0][1][0], "確認しよう")
        self.assertEqual(self.converter.segment("きほんしよう"), ["きほん", "しよう"])
        self.assertEqual(self.converter.segment("かれはこうえんでて"), ["かれは", "こうえん", "でて"])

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


class LiveTest(unittest.TestCase):
    """ライブ変換(設定 live_conversion)。EngineTest の準備をそのまま使う。"""
    setUpClass = classmethod(EngineTest.setUpClass.__func__)
    tearDown = EngineTest.tearDown

    def setUp(self):
        EngineTest.setUp(self)
        self.e.settings["live_conversion"] = True
        self.e.settings["live_delay_ms"] = 0
        old, engine_mod.LIVE_SETTLE = engine_mod.LIVE_SETTLE, 0.02  # 手が止まったとみなすまでを短く
        self.addCleanup(setattr, engine_mod, "LIVE_SETTLE", old)

    def wait_live(self):
        """変換が届き、手が止まったとみなされる(最後の文節も変換で見せる)まで待つ。"""
        for _ in range(300):
            with self.e.lock:
                if self.e.live and self.e.live[0] == self.e.romaji.kana == self.e.live_settled:
                    break
            time.sleep(0.01)
        self.app.apply(self.e.handle("1:1", "STATE"))

    def test_converts_while_typing_and_enter_commits(self):
        self.app.type("tesuto")
        self.wait_live()
        self.assertEqual(self.app.comp, "テスト")
        self.assertIsNone(self.e.view())  # 打っている間は候補ウィンドウを出さない
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("テスト", ""))
        self.assertEqual(self.e.context, "テスト")

    def erase(self, slow, vk=0x08):
        """入力中の文字を全部消す。slow なら、1 字消すたびに次の変換が届くまで待つ。"""
        for _ in range(20):
            if not self.app.comp:
                return
            converting = self.e.segments is not None  # Space の変換からかなに戻っただけなら、次の変換は届かない
            self.app.key(vk)
            if slow and not converting and len(self.e.romaji.kana) >= engine_mod.LIVE_MIN_KANA:  # これより短いと変換は届かない
                self.wait_live()
        self.assertEqual(self.app.comp, "")

    def assemble(self, how):
        EngineTest.convert_pick(self, "taiji", "胎児")
        EngineTest.backspace(self, 1, how)
        EngineTest.convert_pick(self, "sibou", "脂肪")
        EngineTest.backspace(self, 1, how)
        self.app.type("g")  # 次を打ち始めたところで登録する
        got = {r: self.e.user_words.lookup(r) for r in ("たいし", "たい", "たし", "たいい")}
        self.app.key(0x1B)
        return got

    def test_assembled_word_after_erasing_live_text(self):
        # 表示を見て消す速さ、Space で変換してから消すか、キーの届き方によらず、たいし で登録する
        want = {"たいし": [("胎脂", 1)], "たい": [], "たし": [], "たいい": []}
        for how in ("test", "key", "both"):
            for slow in (False, True):
                for start in ("live", "live-esc", "space", "space-esc"):
                    with self.subTest(how=how, slow=slow, start=start):
                        self.e.user_words.data = {}
                        self.app.type("taisi")
                        self.wait_live()
                        if start.startswith("space"):
                            self.app.key(0x20)
                            self.app.wait()
                        self.erase(slow, 0x1B if start.endswith("esc") else 0x08)
                        self.assertEqual(self.assemble(how), want)

    def test_assembled_word_after_retyping_in_one_input(self):
        # 1 回の入力の中で打ち間違えて打ち直しても、組み立てた語に合う読みで登録する
        want = {"たいし": [("胎脂", 1)], "たい": [], "たし": [], "たいい": []}
        for first, second in (("tasi", "isi"), ("taii", "isi"), ("taisi", "si"), ("taisi", "ii")):
            with self.subTest(first=first, second=second):
                self.e.user_words.data = {}
                self.app.type(first)
                self.wait_live()
                while self.e.romaji.kana != "た":
                    self.app.key(0x08)
                    if len(self.e.romaji.kana) >= engine_mod.LIVE_MIN_KANA:
                        self.wait_live()
                self.app.type(second)
                self.wait_live()
                self.erase(True)
                self.assertEqual(self.assemble("key"), want)

    def test_enter_before_result_commits_converted(self):
        self.e.settings["live_delay_ms"] = 10_000  # ライブ変換が間に合わない
        self.app.type("tesuto")
        self.assertEqual(self.app.comp, "てすと")
        self.app.key(0x0D)
        for _ in range(300):
            if self.e.pending_commit or self.app.doc:
                break
            time.sleep(0.01)
        if not self.app.doc:
            self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.doc, "テスト")  # かなではなく変換して確定

    def test_space_opens_same_conversion(self):
        self.app.type("tesuto")
        self.wait_live()
        shown = self.app.comp
        self.app.key(0x20)
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, shown)
        self.assertIsNotNone(self.e.view())
        self.app.key(0x20)  # 2 回目の Space は次の候補
        self.assertNotEqual(self.app.comp, shown)

    def test_f6_shows_kana_and_enter_commits(self):
        self.app.type("tesuto")
        self.wait_live()
        self.app.key(0x75)
        self.assertEqual((self.app.doc, self.app.comp), ("", "てすと"))  # その場では確定しない
        time.sleep(0.05)
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "てすと")  # ライブ変換で変換に戻らない
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("てすと", ""))

    def test_short_reading_stays_kana(self):
        self.app.type("ka")
        time.sleep(0.05)
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "か")
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "か")

    def test_stale_result_keeps_matching_segments(self):
        e = self.e
        e.live = ("きょうは", [engine_mod.Segment("きょう", ["今日"]), engine_mod.Segment("は", ["は"])])
        e.romaji.kana = "きょうはいい"
        # 打ち足した: 前の変換のうち最後の文節より前は変換のまま、残りはかな
        self.assertEqual(e.live_text(), "今日はいい")
        e.live = ("きょうはい", [engine_mod.Segment("きょう", ["今日"]), engine_mod.Segment("はい", ["肺"])])
        self.assertEqual(e.live_text(), "今日はいい")
        e.live_settled = "きょうはい"  # 手が止まって 肺 を見せた: 打ち足してもそのまま(かなに戻すとちらつく)
        self.assertEqual(e.live_text(), "今日肺い")
        e.romaji.kana = "きょうはえ"  # 最後の文節の読みが変わった(消して打ち直した): その文節はかな
        self.assertEqual(e.live_text(), "今日はえ")
        e.romaji.kana = "きょう"  # 消した: 残った文節は変換のまま
        self.assertEqual(e.live_text(), "今日")
        # 子音だけ打った(まだかなになっていない): 読みは同じなので見せていた変換のまま、ローマ字を後ろに
        e.romaji.kana, e.romaji.pending = "きょうはい", "k"
        self.assertEqual(e.live_text(), "今日肺k")
        e.live_settled = None
        self.assertEqual(e.live_text(), "今日はいk")

    def test_tail_waits_for_pause_or_next_segment(self):
        """打っている最中の語は先走って変換しない(へん→変、へんか→変化、へんかん→変換 と変わらない)。"""
        e = self.e
        for kana, segs in [("へん", [("へん", "変")]), ("へんか", [("へんか", "変化")]),
                           ("へんかん", [("へんかん", "変換")])]:
            e.romaji.kana = kana
            e.live = (kana, [engine_mod.Segment(r, [t]) for r, t in segs])
            self.assertEqual(e.live_text(), kana)
        e.romaji.kana = "へんかんし"  # 次の文節に進んだ: 前の語は変換で見せる
        e.live = ("へんかんし", [engine_mod.Segment("へんかん", ["変換"]), engine_mod.Segment("し", ["し"])])
        self.assertEqual(e.live_text(), "変換し")
        e.live_settled = "へんかんし"  # 手が止まった: 最後の文節も変換で見せる
        e.live = ("へんかんし", [engine_mod.Segment("へんかん", ["変換"]), engine_mod.Segment("し", ["氏"])])
        self.assertEqual(e.live_text(), "変換氏")

    def test_settles_after_pause(self):
        self.app.type("kyouhaii")
        self.wait_live()
        self.assertEqual(self.e.live_settled, "きょうはいい")
        self.app.type("i")  # 打ち足した: 新しい読みはまだ落ち着いていない
        self.assertNotEqual(self.e.live_settled, self.e.romaji.kana)

    def test_stable_head_is_committed(self):
        e = self.e
        segs = [engine_mod.Segment("きょう", ["今日"]), engine_mod.Segment("は", ["は"]),
                engine_mod.Segment("てんき", ["天気"])]
        e.romaji.kana = "きょうはてんき"
        e.live = ("きょうはてんき", segs)
        e.live_heads = [("きょう", "今日")] * (engine_mod.LIVE_HEAD_STABLE - 1)
        e.commit_live_head()
        self.assertEqual(e.pending_commit, "")  # まだ回数が足りない
        e.live_heads.append(("きょう", "今日"))
        e.commit_live_head()
        self.assertEqual(e.pending_commit, "今日")
        self.assertEqual(e.romaji.kana, "はてんき")
        self.assertEqual(e.context[-2:], "今日")
        self.assertEqual(e.live_text(), "はてんき")  # 残りは前の変換のまま(最後の文節は打っている最中なのでかな)

    def test_head_not_committed_when_changing(self):
        e = self.e
        e.romaji.kana = "きしゃのてんき"
        e.live = ("きしゃのてんき", [engine_mod.Segment("きしゃ", ["汽車"]), engine_mod.Segment("の", ["の"]),
                                     engine_mod.Segment("てんき", ["天気"])])
        e.live_heads = [("きしゃ", "記者")] * 3 + [("きしゃ", "汽車")] * (engine_mod.LIVE_HEAD_STABLE - 1)
        e.commit_live_head()
        self.assertEqual(e.pending_commit, "")

    def test_learned_choice_shows_live(self):
        self.e.learned = {"てすと": {"てすと": 2}}
        self.app.type("tesuto")
        self.wait_live()
        self.assertEqual(self.app.comp, "てすと")

    def test_off_by_default(self):
        self.assertFalse(FakeSettings()["live_conversion"])


class ExnerLMTest(unittest.TestCase):
    """Exner LM の、モデルを使わない部分(道筋・文節・候補)と engine とのつなぎ。点数は手で与える。"""

    EDGES = [(0, 3, "彼", 0), (0, 2, "かれ", 0), (2, 3, "は", 0), (0, 2, "彼", 0), (3, 7, "公園", 0), (3, 7, "講演", 0),
             (7, 8, "で", 0), (7, 8, "出", 0), (8, 9, "て", 0), (8, 9, "手", 0)]
    SCORES = [-9, 1, 2, 3, 5, 4, 2, 0, 1, 3]

    def analysis(self):
        return exner_lm.Analysis("かれはこうえんでて", self.EDGES, self.SCORES)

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
        an = exner_lm.Analysis("2024ねん", [(i, i + 1, c, 0) for i, c in enumerate("2024")] + [(4, 6, "年", 0)], [1] * 5)
        self.assertEqual(an.bunsetsu(), [(0, 4), (4, 6)])

    def test_volitional_glues_to_verb_but_kanji_noun_splits(self):
        an1 = exner_lm.Analysis("かくにんしよう", [(0, 4, "確認", 0), (4, 7, "しよう", 0), (4, 7, "仕様", 0)], [2, 3, 1])
        self.assertEqual(an1.bunsetsu(), [(0, 7)])
        an2 = exner_lm.Analysis("かくにんしよう", [(0, 4, "確認", 0), (4, 6, "しよ", 0), (6, 7, "う", 0)], [2, 2, 1])
        self.assertEqual(an2.bunsetsu(), [(0, 7)])
        an3 = exner_lm.Analysis("かくにんしよう", [(0, 4, "確認", 0), (4, 7, "しよう", 0), (4, 7, "仕様", 0)], [2, 1, 3])
        self.assertEqual(an3.bunsetsu(), [(0, 4), (4, 7)])
        an4 = exner_lm.Analysis("にしよう", [(0, 1, "に", 0), (1, 3, "しよ", 0), (3, 4, "う", 0)], [1, 2, 1])
        self.assertEqual(an4.bunsetsu(), [(0, 4)])

    def test_bunsetsu_best_and_split_alternatives(self):
        an = self.analysis()
        self.assertEqual(an.bunsetsu_best(0, 3), (5.0, "彼は"))
        self.assertEqual(an.bunsetsu_best(3, 9), (8.0, "公園でて"))  # かなの「て」はくっつく
        # 「と影」が 1 位でも、つないだ「とかげ」は 1 文節の「蜥蜴」として比べる
        an = exner_lm.Analysis("とかげ", [(0, 1, "と", 0), (1, 3, "影", 0), (0, 3, "蜥蜴", 0), (0, 3, "とかげ", 0)],
                               [3, 3, 2, 1])
        self.assertEqual(an.bunsetsu(), [(0, 1), (1, 3)])
        self.assertEqual(an.bunsetsu_best(0, 3), (2.0, "蜥蜴"))
        self.assertIsNone(an.bunsetsu_best(0, 2))
        self.assertEqual(splits.alternatives("とかげ", [(0, 1), (1, 3)], "と影", an.bunsetsu_best),
                         [(["とかげ"], ["蜥蜴"])])

    def test_split_neighbors(self):
        got = {tuple(map(tuple, b)) for b in splits.neighbors([(0, 2), (2, 5)], 5)}
        self.assertIn(((0, 5),), got)                        # つなぐ
        self.assertIn(((0, 1), (1, 5)), got)                 # ずらす
        self.assertIn(((0, 2), (2, 3), (3, 5)), got)         # 割る
        self.assertNotIn(((0, 2), (2, 5)), got)              # 今の区切りは入れない

    def test_split_never_starts_with_small_kana(self):
        """「き｜ょう」のように、小さいかな・っ・ん・ー が文節の頭に来る区切りは出さない。"""
        got = splits.alternatives("きょうは", [(0, 4)], "今日は", lambda a, b: (0.0, f"{a}-{b}"), k=99)
        starts = {r[1][0] for r, _ in got if len(r) > 1}
        self.assertNotIn("ょ", starts)
        self.assertIn("う", starts)

    def test_engine_split_switch_with_exner_lm(self):
        an = exner_lm.Analysis("とかげ", [(0, 1, "と", 0), (1, 3, "影", 0), (0, 3, "蜥蜴", 0), (0, 3, "とかげ", 0)],
                               [3, 3, 2, 1])

        class Fake:
            name, provider = "fake", "CPUExecutionProvider"

            def touch(self):
                pass

            def ready(self):
                return True

            def analyze(self, context, reading, extra=(), bonus=0.0):
                return an

            convert = exner_lm.ExnerLM.convert

        saved = exner_lm._model
        exner_lm._model = Fake()
        try:
            engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
            engine_mod.USER_WORDS_PATH = os.path.join(tempfile.mkdtemp(), "user_words.json")
            settings = FakeSettings()
            settings["ai_enabled"] = True
            e = engine_mod.Engine(Converter(), settings, lambda what: None)
            app = FakeApp(e)
            app.type("tokage ")
            app.wait()
            app.apply(e.handle("1:1", "STATE"))
            self.assertEqual(([s.reading for s in e.segments], app.comp), (["と", "かげ"], "と影"))
            app.key(0xBF, engine_mod.CTRL)
            app.wait()
            app.apply(e.handle("1:1", "STATE"))
            self.assertEqual(([s.reading for s in e.segments], app.comp), (["とかげ"], "蜥蜴"))
            app.key(0xBF, engine_mod.CTRL)  # 案は 1 つだけ: 元に戻る
            app.wait()
            app.apply(e.handle("1:1", "STATE"))
            self.assertEqual(([s.reading for s in e.segments], app.comp), (["と", "かげ"], "と影"))
        finally:
            exner_lm._model = saved

    def test_unseen_reading_follows_the_draft(self):
        # 「にほん→日本」は学習に無い読みなので、モデルはかなのままを高く付ける。下書きの語なら、かなと同じ点数まで引き上げる
        class Fake:
            blind = {("にほん", "日本"), ("にほん", "二本")}

        edges = [(0, 3, "にほん", 2892), (0, 3, "二本", 3000), (0, 3, "日本", 730), (0, 1, "に", 0), (1, 3, "ほん", 0)]
        nocost = [0.5, -4.0, -3.0, 0.2, 1.0]
        exner_lm.ExnerLM.lift_blind(Fake(), "にほん", edges, nocost, {(0, 3, "日本")})
        self.assertEqual(nocost, [0.5, -4.0, 1.2, 0.2, 1.0])  # 下書きの「日本」だけ、に+ほん の 1.2 まで上がる

    def test_engine_uses_exner_lm(self):
        class Fake:
            name, provider = "fake", "CPUExecutionProvider"

            def touch(self):
                pass

            def ready(self):
                return True

            def convert(self, mozc, context, readings, auto=True, extra=(), bonus=0.0):
                self.context = context
                return [("あう", ["合う", "会う", "遭う"])], [{"会う": 0.9, "合う": 0.1}]

        fake, saved = Fake(), exner_lm._model
        exner_lm._model = fake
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
            self.assertEqual((seg.base_top, seg.ai_moved, seg.cands), ("合う", True, ["会う", "合う", "遭う"]))
            self.assertEqual(e.cache[e.key]["engine"], "exner-lm")
        finally:
            exner_lm._model = saved

    def test_engine_uses_mozc_while_exner_lm_restarts(self):
        """しばらく使わずに手放した Exner LM を読み直している間は Mozc で返し、読み終えたら Exner LM で変換し直す。"""
        class Waking:
            name, provider = "waking", "CPUExecutionProvider"
            up, touched = False, 0

            def touch(self):
                self.touched += 1

            def ready(self):
                return self.up

            def convert(self, mozc, context, readings, auto=True, extra=(), bonus=0.0):
                return [("あう", ["会う", "合う"])], [{"会う": 0.9, "合う": 0.1}]

        model, saved = Waking(), exner_lm._model
        exner_lm._model = model
        try:
            engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
            settings = FakeSettings()
            settings["ai_enabled"] = True
            e = engine_mod.Engine(Converter(), settings, lambda what: None)
            app = FakeApp(e)
            app.type("au ")
            app.wait()
            self.assertGreater(model.touched, 0)
            self.assertNotEqual(e.cache[e.key].get("engine"), "exner-lm")  # 読み直している間は Mozc
            model.up = True
            key, entry = e.ensure(["あう"], e.context)
            for _ in range(200):
                if entry.get("engine") == "exner-lm":
                    break
                time.sleep(0.01)
            self.assertEqual(entry.get("engine"), "exner-lm")
        finally:
            exner_lm._model = saved

    def test_engine_falls_back_when_exner_lm_fails(self):
        class Broken:
            name, provider = "broken", "CPUExecutionProvider"

            def touch(self):
                pass

            def ready(self):
                return True

            def convert(self, *a, **k):
                raise RuntimeError("boom")

        saved, saved_lm = exner_lm._model, (local_lm.rerank, local_lm.loading)
        exner_lm._model = Broken()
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
            self.assertEqual(e.cache[e.key]["error"], "exner-lm")
        finally:
            exner_lm._model = saved
            local_lm.rerank, local_lm.loading = saved_lm


class PrivacyTest(unittest.TestCase):
    """配布版は入力した文章を記録しない。書くのは、覚えた変換(user_dict.json)と登録した語(user_words.json)だけ。"""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_typing_writes_only_learning_files(self):
        import builtins
        saved = local_lm.rerank, local_lm.loading, engine_mod.DICT_PATH, engine_mod.USER_WORDS_PATH, builtins.open
        local_lm.rerank = lambda ctx, segs: [None] * len(segs)
        local_lm.loading = lambda: False
        d = tempfile.mkdtemp()
        engine_mod.DICT_PATH = os.path.join(d, "user_dict.json")
        engine_mod.USER_WORDS_PATH = os.path.join(d, "user_words.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        e = engine_mod.Engine(Converter(), settings, lambda what: None)
        app = FakeApp(e)
        written, real_open = [], builtins.open

        def spy(file, mode="r", *args, **kwargs):
            if any(c in mode for c in "wax+"):
                written.append(os.path.abspath(str(file)))
            return real_open(file, mode, *args, **kwargs)

        builtins.open = spy
        try:
            app.doc = "前の文。"
            for romaji in ("kyouha", "ame", "desu"):
                app.type(romaji + " ")
                app.wait()
                app.apply(e.handle("1:1", "STATE"))
                app.key(0x20)  # 2 番目の候補を選ぶ(覚えた変換が書かれる)
                app.key(0x20)
                app.key(0x0D)
            app.type("ka")
            app.key(0x0D)
            app.key(0x08)  # 確定のあとの BackSpace
            e.pool.shutdown(wait=True)
        finally:
            builtins.open = saved[4]
            local_lm.rerank, local_lm.loading, engine_mod.DICT_PATH, engine_mod.USER_WORDS_PATH = saved[:4]
        # user_dict.json.tmp は user_dict.json を置き換える前の書きかけ(中身は同じ)。終わったあとには残らない。
        allowed = {os.path.join(d, "user_dict.json"), os.path.join(d, "user_dict.json.tmp"),
                   os.path.join(d, "user_words.json")}
        self.assertTrue(set(written) <= allowed, written)
        self.assertEqual(set(os.listdir(d)) - {"user_dict.json", "user_words.json"}, set())

    def test_log_leaves_out_exception_messages(self):
        import io
        import logging
        from exner.config import NoDataFormatter
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        handler.setFormatter(NoDataFormatter("%(message)s"))
        logger = logging.getLogger("exner.test-privacy")
        logger.addHandler(handler)
        logger.propagate = False
        secret = "".join(["ひみつ", "のよみ"])  # ソースの行に出ないように組み立てる
        try:
            {}[secret]
        except KeyError:
            logger.exception("conversion failed")
        self.assertIn("KeyError", buf.getvalue())
        self.assertNotIn("ひみつのよみ", buf.getvalue())

    def test_source_has_no_recording(self):
        """前面のウィンドウ名・アプリ名を調べる処理や、記録の仕組みがコードにない。通信するのは updater.py だけ。"""
        banned = ["GetWindowText", "QueryFullProcessImageName", "history", "jsonl"]
        network = ["urllib", "http.client", "requests", "WinHttp", "InternetOpen", "URLDownload", "URLSession",
                   "NSURL", "curl"]
        for top in ("src", "tip", os.path.join("packaging", "macos")):
            for dirpath, _, files in os.walk(os.path.join(self.ROOT, top)):
                for name in files:
                    if not name.endswith((".py", ".cpp", ".h", ".swift")):
                        continue
                    with open(os.path.join(dirpath, name), encoding="utf-8", errors="replace") as f:
                        text = f.read()
                    for word in banned + ([] if name == "updater.py" else network):
                        self.assertNotIn(word, text, f"{name}: {word}")

    def test_updater_sends_nothing_about_the_user(self):
        """updater.py は決まった URL に、決まったヘッダーで GET するだけ。入力・辞書・設定・端末の情報を読まない。"""
        with open(os.path.join(self.ROOT, "src", "exner", "updater.py"), encoding="utf-8") as f:
            text = f.read()
        imports = [line.strip() for line in text.splitlines() if line.startswith(("import ", "from "))]
        # resource_path は同梱ファイル(reuse.json)の展開先パスを返すだけ。ユーザーの設定・辞書・端末情報は読まない
        self.assertEqual([i for i in imports if i.startswith("from ")],
                         ["from . import __version__", "from .config import resource_path"])
        for word in ("data=", "method=", "settings", "user_dict", "user_words", "engine", "getnode", "uuid",
                     "platform", "socket", "environ", "getlogin"):
            self.assertNotIn(word, text.split('"""', 2)[2], word)
        from exner import updater
        self.assertEqual(updater.HEADERS["User-Agent"], "Exner-IME")
        self.assertEqual(updater.MANIFEST, "https://exner.jp/download/latest.json")


class RerankGuardTest(unittest.TestCase):
    def test_rerank_when_top_is_symbol(self):
        # 先頭の候補が記号(%)で点から外れても落ちない(以前は KeyError)
        from exner import local_lm

        class Fake:
            def scores(self, context, segments, i):
                return {c: 0.0 for c in segments[i][1]}
        saved, local_lm._model = local_lm._model, Fake()
        try:
            out = local_lm.rerank("", [("ぱーせんと", ["%", "パーセント", "％"])])
        finally:
            local_lm._model = saved
        self.assertEqual(set(out[0]), {"パーセント"})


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


@unittest.skipUnless(sys.platform == "win32", "Windows の名前付きパイプ専用")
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


@unittest.skipIf(sys.platform == "win32", "UNIX ドメインソケット専用")
class UnixSocketTest(unittest.TestCase):
    """macOS / Linux 用の UNIX ドメインソケット通信と実文字(ch)指定の確認。"""

    def test_unix_socket_and_explicit_char(self):
        import socket
        from exner import posix_ipc
        sock_path = os.path.join(tempfile.mkdtemp(), "exner.sock")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        e = engine_mod.Engine(Converter(), settings, lambda what: None)
        srv = posix_ipc.UnixSocketServer(e.handle, path=sock_path)
        srv.start()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(sock_path)
            s.sendall(b"CLIENT\tmac:1\nKEY\t186\t0\t\t-\n")
            data = b""
            while data.count(b"\n") < 2:
                data += s.recv(1024)
            lines = data.decode("utf-8").splitlines()
            self.assertEqual(lines[0], "OK")
            self.assertEqual(lines[1], "1\t\tー")


if __name__ == "__main__":
    unittest.main()

class FeedbackTest(unittest.TestCase):
    def test_url_has_only_version_and_os(self):
        from exner import __version__, feedback
        url = feedback.feedback_url()
        self.assertTrue(url.startswith("https://exner.jp/feedback?"))
        self.assertEqual(url, f"https://exner.jp/feedback?v={__version__}&os={feedback.os_name()}")


class KanaInputTest(unittest.TestCase):
    """かな入力(設定 kana_input)。JIS のかなの刻印どおり、キーの場所でかなになる。"""

    @classmethod
    def setUpClass(cls):
        cls.converter = Converter()

    def setUp(self):
        self.saved = local_lm.rerank, local_lm.loading, engine_mod.key_char
        local_lm.rerank = lambda ctx, segs: [None] * len(segs)
        local_lm.loading = lambda: False
        engine_mod.key_char = lambda vk, shift: JIS.get((vk, shift))
        engine_mod.DICT_PATH = os.path.join(tempfile.mkdtemp(), "user_dict.json")
        engine_mod.USER_WORDS_PATH = os.path.join(tempfile.mkdtemp(), "user_words.json")
        settings = FakeSettings()
        settings["ai_enabled"] = False
        settings["kana_input"] = True
        self.e = engine_mod.Engine(self.converter, settings, lambda what: None, lambda c: None)
        self.app = FakeApp(self.e)

    def tearDown(self):
        local_lm.rerank, local_lm.loading, engine_mod.key_char = self.saved

    def keys(self, *vks):
        for vk in vks:
            shift = isinstance(vk, tuple)
            self.app.key(vk[0] if shift else vk, engine_mod.SHIFT if shift else 0)

    def test_letters_digits_and_symbols(self):
        # t a f d ;(れ) :(け) 0(わ) , .  → かちはしれけわね る
        self.keys(0x54, 0x41, 0x46, 0x44, 0xBB, 0xBA, 0x30, 0xBC, 0xBE, 0xE2, 0xDC)
        self.assertEqual((self.app.doc, self.app.comp), ("", "かちはしれけわねるろー"))

    def test_shift_gives_small_kana_and_punctuation(self):
        self.keys((0x30,), (0x33,), (0x37,), (0x5A,), (0x45,), (0xBC,), (0xBE,), (0xDB,), (0xDD,), (0xBF,))
        self.assertEqual(self.app.comp, "をぁゃっぃ、。「」・")

    def test_dakuten_and_handakuten(self):
        self.keys(0x54, 0xC0, 0x46, 0xDB, 0x34, 0xC0, 0x59, 0xC0)  # か゛ は゜ う゛ ん゛
        self.assertEqual(self.app.comp, "がぱゔん゛")
        self.app.key(0x08)
        self.assertEqual(self.app.comp, "がぱゔん")
        self.app.key(0x08)
        self.app.key(0x08)
        self.assertEqual(self.app.comp, "がぱ")  # ゔ は 1 字で消える

    def test_converts_and_commits(self):
        self.keys(0x57, 0xC0, 0x52, 0x54)  # て゛すか → ですか
        self.assertEqual(self.app.comp, "ですか")
        self.app.key(0x0D)
        self.assertEqual((self.app.doc, self.app.comp), ("ですか", ""))
        self.keys(0x57, 0x52, 0x53)  # てすと
        self.app.key(0x20)
        self.app.wait()
        self.app.apply(self.e.handle("1:1", "STATE"))
        self.assertEqual(self.app.comp, "テスト")
        self.keys(0x31)  # 変換中の 1 は候補の番号ではなく ぬ: 確定して続ける
        self.assertEqual((self.app.doc, self.app.comp), ("ですかテスト", "ぬ"))

    def test_key_position_from_mac_and_linux(self):
        # 英字配列で ; を打っても、キーの場所(:の位置 = け)で決める
        r = self.e.handle("1:1", "KEY\t186\t0\t\t;\t186")
        self.assertEqual(r.split("\t")[2], "け")
        r = self.e.handle("1:1", "KEY\t186\t1\t\t)\t48")  # Shift+0 の場所 → を
        self.assertEqual(r.split("\t")[2], "けを")

    def test_numpad_and_ctrl_pass_through(self):
        self.assertFalse(self.app.key(0x60))
        self.assertFalse(self.app.key(0x43, engine_mod.CTRL))

    def test_romaji_when_off(self):
        self.e.settings["kana_input"] = False
        self.app.type("ka")
        self.assertEqual(self.app.comp, "か")


class KeysAndSymbolsTest(unittest.TestCase):
    """スペースの幅、テンキー、macOS の Option で打つ記号、記号の読みで登録した語。"""

    @classmethod
    def setUpClass(cls):
        cls.converter = Converter()

    setUp, tearDown = KanaInputTest.setUp, KanaInputTest.tearDown

    def mac(self, vk, mods=0, ch="", pos=""):
        r = self.e.handle("1:1", f"KEY\t{vk}\t{mods}\t\t{ch}\t{pos}").split("\t")
        return r[0] == "1", r[1], r[2]

    def romaji(self):
        self.e.settings["kana_input"] = False

    def press_space(self, before, mods=0, test=True):
        """before の後ろで Space を押した後の文章(前の確定の影響を受けないよう、別の入力欄に移ってから)。"""
        self.e.handle("1:1", "FOCUS")
        self.app.doc = before
        if test:
            got = self.app.key(0x20, mods)
        else:  # Mac・Linux は KEY だけを送る
            r = self.e.handle("1:1", f"KEY\t32\t{mods}\t{engine_mod.escape(before)}").split("\t")
            got = r[0] == "1"
            self.app.doc += r[1]
        return self.app.doc[len(before):] if got else "app"

    def test_space_auto(self):
        self.assertEqual(DEFAULTS["space_mode"], "auto")
        for before, plain, shifted in (("", "\u3000", " "), ("日本", "\u3000", " "), ("です。", "\u3000", " "),
                                       ("PDF", " ", "\u3000"), ("2026", " ", "\u3000"), ("a ", " ", "\u3000"),
                                       ("ｱ", " ", "\u3000"), ("ＡＢ", "\u3000", " "), ("あ\u3000", "\u3000", " "),
                                       ("abc\n", "\u3000", " ")):
            self.assertEqual(self.press_space(before), plain, before)
            self.assertEqual(self.press_space(before, engine_mod.SHIFT), shifted, before)
            # KEY だけのときは、半角はアプリに入れてもらう
            self.assertEqual(self.press_space(before, test=False), "app" if plain == " " else plain, before)

    def test_space_auto_after_commit(self):
        """確定した直後は、アプリの知らせる文章が古くても、入れた文字に合わせる。"""
        self.romaji()
        for c in "PDF":
            self.app.key(ord(c), engine_mod.SHIFT)
        self.app.key(0x0D)
        self.assertEqual(self.app.doc, "PDF")
        self.assertEqual(self.e.handle("1:1", "KEY\t32\t0\tです"), "0\t\t")  # 古い文章
        self.assertEqual(self.e.handle("1:1", "KEY\t32\t0\t"), "0\t\t")  # 半角の空白の後ろも半角
        self.e.handle("1:1", "KEY\t37\t0\tです")  # ← で動いたら、アプリの知らせる文章を見る
        self.assertEqual(self.e.handle("1:1", "KEY\t32\t0\tです").split("\t")[1], "\u3000")

    def test_space_width(self):
        for kana in (False, True):
            self.e.settings["kana_input"] = kana
            self.e.settings["space_mode"] = "half"
            self.assertFalse(self.app.key(0x20))  # 半角はアプリに渡す
            self.app.doc = ""
            self.assertTrue(self.app.key(0x20, engine_mod.SHIFT))
            self.assertEqual((self.app.doc, self.app.comp), ("\u3000", ""))
            self.e.settings["space_mode"] = "full"
            self.app.doc = ""
            self.assertTrue(self.app.key(0x20))
            self.assertEqual((self.app.doc, self.app.comp), ("\u3000", ""))
            self.assertFalse(self.app.key(0x20, engine_mod.SHIFT))
            self.assertFalse(self.app.key(0x20, engine_mod.CTRL))
            self.assertFalse(self.app.key(0x20, engine_mod.ALT))
        self.e.set_enabled(False)
        self.assertFalse(self.app.key(0x20))  # 英字のときは半角のまま

    def test_space_still_converts(self):
        self.romaji()
        self.e.settings["space_mode"] = "full"
        self.app.type("tesuto")
        self.app.key(0x20)
        self.app.wait()
        self.assertIsNotNone(self.e.segments)
        self.app.key(0x0D)
        self.assertNotIn("\u3000", self.app.doc)

    def test_numpad(self):
        for kana in (False, True):
            self.e.settings["kana_input"] = kana
            for vk in engine_mod.NUMPAD:
                self.assertFalse(self.app.key(vk))  # 入力中でなければアプリが半角で入れる
            self.app.key(0x41)
            for vk in (0x61, 0x6D, 0x62, 0x6F, 0x63, 0x6E, 0x65):
                self.assertTrue(self.app.key(vk))
            self.assertEqual(self.app.comp, ("ち" if kana else "あ") + "1-2/3.5")
            self.app.key(0x1B)

    def test_numpad_picks_candidate(self):
        self.keys = KanaInputTest.keys.__get__(self)
        self.keys(0x57, 0x52, 0x53)  # てすと
        self.app.key(0x20)
        self.app.wait()
        want = self.e.segments[0].cands[1]
        self.app.key(0x62)
        self.assertEqual(self.e.segments[0].text, want)
        self.app.key(0x6B)  # 記号は確定して続ける
        self.assertEqual((self.app.doc, self.app.comp), (want, "+"))

    def test_option_symbol(self):
        alt = engine_mod.ALT
        self.assertEqual(self.mac(0xBB, alt, "…", 0xBB), (False, "", ""))  # 入力中でなければアプリが入れる
        self.assertEqual(self.mac(0x41, 0, "a", 0x41)[2], "ち")
        self.assertEqual(self.mac(0xBB, alt, "…", 0xBB), (True, "", "ち…"))
        self.assertEqual(self.mac(0x41, alt, "a", 0x41), (True, "", "ち…"))  # ほかの Option は今までどおり無視
        self.e.reset()
        self.romaji()
        self.mac(0x41, 0, "a", 0x41)
        self.assertEqual(self.mac(0xBB, alt, "…", 0xBB)[2], "あ…")
        self.assertEqual(self.mac(0x0D)[1:], ("あ…", ""))

    def test_symbol_reading(self):
        for typed, want in (("()", "（）"), ("...", "。。。"), ("・・・", "・・・"), ("///", "・・・"), ("->", "ー＞"),
                            ("／", "・"), ("〜", "～"), ("カッコ()", "かっこ（）"), ("¥", "￥"), ("abc", None), ("漢", None),
                            ("a(", None), ("( )", None), ("", None)):
            self.assertEqual(reading_of(typed), want, typed)
        self.assertTrue(is_symbols("（）"))
        self.assertFalse(is_symbols("かっこ（"))

    def test_symbol_word(self):
        self.romaji()
        for r, w in (("()", "（）"), ("///", "…"), ("*", "※")):
            self.e.user_words.add(reading_of(r), w, "manual", n=2)
        for typed, want in (("///", "…"), ("()", "（）"), ("*", "※")):
            self.app.type(typed)
            self.app.key(0x20)
            self.app.wait()
            if typed == "*":  # モデルが無くても、記号 1 つの文節なら先頭に出る
                self.assertEqual(self.e.segments[0].text, want)
            else:
                seg = engine_mod.Segment(reading_of(typed), [reading_of(typed)])
                self.e.apply_user_word(seg)
                self.assertEqual(seg.cands[0], want)
            self.app.key(0x1B)
            self.app.key(0x1B)


class KanaTablesTest(unittest.TestCase):
    def test_mac_and_linux_tables_cover_every_kana_key(self):
        from exner import kana_input
        self.assertEqual(set(kana_input.MAC_KEYCODE_TO_VK.values()), set(kana_input.KANA_KEYS))
        self.assertEqual(set(kana_input.EVDEV_TO_VK.values()), set(kana_input.KANA_KEYS))
        self.assertEqual(len(kana_input.KANA_KEYS), 48)


class Release150FeaturesTest(unittest.TestCase):
    """1.5.0 新機能および利用者フィードバック修正の網羅テスト。"""

    @classmethod
    def setUpClass(cls):
        cls.converter = Converter()

    def setUp(self):
        self.saved = local_lm.rerank, local_lm.loading, engine_mod.key_char
        local_lm.rerank = lambda ctx, segs: [None] * len(segs)
        local_lm.loading = lambda: False
        engine_mod.key_char = lambda vk, shift: JIS.get((vk, shift))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        engine_mod.DICT_PATH = os.path.join(self.tmp.name, "user_dict.json")
        engine_mod.USER_WORDS_PATH = os.path.join(self.tmp.name, "user_words.json")
        self.events = []
        settings = FakeSettings()
        settings["ai_enabled"] = False
        settings["live_conversion"] = False
        self.e = engine_mod.Engine(self.converter, settings, lambda what: self.events.append(what), lambda c: None)
        self.app = FakeApp(self.e)

    def tearDown(self):
        self.e.pool.shutdown(wait=True)
        local_lm.rerank, local_lm.loading, engine_mod.key_char = self.saved

    def test_missing_romaji_and_dead_consonant_typo_recovery(self):
        # fyu -> ふゅ, xke -> ヶ, xka -> ヵ, wyi -> ゐ, wye -> ゑ, twa -> とぁ, vyu -> ゔゅ
        for src, want in (("fyu", "ふゅ"), ("fya", "ふゃ"), ("fyo", "ふょ"), ("vyu", "ゔゅ"),
                          ("xka", "ヵ"), ("lke", "ヶ"), ("wyi", "ゐ"), ("wye", "ゑ"), ("twa", "とぁ")):
            self.assertEqual(kana(src), want, src)

        # @haireriah 報告: cytto (ｃｙっと) -> BackSpace×2 -> otto -> ちょっと
        r = Romaji()
        for ch in "cytto":
            r.feed(ch)
        self.assertEqual(r.text(), "ｃｙっと")
        r.backspace()
        r.backspace()
        self.assertEqual(r.text(), "ｃｙ")
        for ch in "otto":
            r.feed(ch)
        self.assertEqual(r.text(), "ちょっと")

        # カーソル左移動から o を挿入しても ちょっと に復帰する
        r2 = Romaji()
        for ch in "cytto":
            r2.feed(ch)
        r2.left()
        r2.left()
        r2.feed("o")
        self.assertEqual(r2.text(), "ちょっと")

        # Shift 大文字で始めた英単語 (Python) は壊さない
        r3 = Romaji()
        r3.add_letter("P")
        r3.add_letter("y")
        r3.feed("o")
        self.assertEqual(r3.text(), "Pyお")

    def test_reading_field_live_romaji_conversion(self):
        from exner.romaji import convert_reading_romaji
        s, cur = "", 0
        for ch in "taisi":
            s = s[:cur] + ch + s[cur:]
            s, cur = convert_reading_romaji(s, cur + 1, flush=False)
        self.assertEqual((s, cur), ("たいし", 3))

        # 末尾の単独 n は flush=True で ん に確定
        self.assertEqual(convert_reading_romaji("にほn", flush=True), ("にほん", 3))
        self.assertEqual(convert_reading_romaji("merutaipu", flush=True), ("めるたいぷ", 5))

        # 打ち間違い cyt -> BS -> cyo -> ちょ
        s, cur = convert_reading_romaji("cyt", 3, flush=False)
        self.assertEqual(s, "cyt")
        s = s[:-1]  # BackSpace -> "cy"
        s, cur = convert_reading_romaji(s + "o", 3, flush=False)
        self.assertEqual(s, "ちょ")

    def test_preedit_cursor_editing_and_key_ex(self):
        # "aiueo" -> Home -> "k" + "a" -> "かあいうえお", End, Left, Delete, BackSpace
        self.app.type("aiueo")
        resp = self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_HOME}\t0\t")
        parts = resp.split("\t")
        self.assertEqual((parts[2], parts[3]), ("あいうえお", "0"))
        self.e.handle("1:1", f"KEY_EX\t{ord('K')}\t0\t\tk")
        resp = self.e.handle("1:1", f"KEY_EX\t{ord('A')}\t0\t\ta")
        parts = resp.split("\t")
        self.assertEqual((parts[2], parts[3]), ("かあいうえお", "1"))
        # Delete でカーソル直後の「あ」を消す
        resp = self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_DELETE}\t0\t")
        self.assertEqual(resp.split("\t")[2], "かいうえお")
        # End -> Left -> BackSpace で「え」を消す
        self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_END}\t0\t")
        self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_LEFT}\t0\t")
        resp = self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_BACK}\t0\t")
        self.assertEqual(resp.split("\t")[2], "かいうお")

    def test_punctuation_symbol_widths_and_custom_romaji(self):
        from exner import romaji as rom_mod
        self.e.settings["punct_mode"] = "comma_period"
        self.e.settings["slash_mode"] = "slash"
        self.e.settings["bracket_mode"] = "square"
        self.e.settings["wave_mode"] = "wave"
        self.e.settings["symbol_width"] = "half"
        self.e.settings["digit_width"] = "full"
        self.e.reset()
        self.app.type("a,b.1/2[x]~")
        self.assertEqual(self.app.comp, "あ，ｂ．１/２[ｘ]~")
        self.e.settings["symbol_width"] = "full"
        self.e.reset()
        self.app.type("~")
        self.assertEqual(self.app.comp, "〜")
        self.e.reset()

        # カスタムローマ字表 TSV の読み込みとリセット
        tsv = os.path.join(self.tmp.name, "custom.tsv")
        dst = os.path.join(self.tmp.name, "romaji_table.tsv")
        with open(tsv, "w", encoding="utf-8") as f:
            f.write("# Mozc compatible TSV\nzq\tテスト語\n")
        saved_path = rom_mod.ROMAJI_TABLE_PATH
        rom_mod.ROMAJI_TABLE_PATH = dst
        try:
            self.assertGreater(rom_mod.import_romaji_table(tsv), len(rom_mod.ROMAJI))
            self.assertEqual(kana("zq"), "テスト語")
            rom_mod.reset_romaji_table()
            self.assertNotEqual(kana("zq"), "テスト語")
        finally:
            rom_mod.reset_romaji_table(dst)
            rom_mod.ROMAJI_TABLE_PATH = saved_path

    def test_mode_switching_us_jis_alt_tap_and_per_app(self):
        # @shirohebi_sub_ 報告: US 配列の Ctrl+Space および Alt+`
        engine_mod.key_char = lambda vk, shift: "@" if (vk, shift) == (0x32, True) else None  # US 配列
        self.assertTrue(self.e.enabled)
        self.assertTrue(self.app.key(engine_mod.VK_SPACE, engine_mod.CTRL))
        self.assertFalse(self.e.enabled)
        # Alt + ` (VK_OEM_3 + ALT) でオンに戻る
        self.assertTrue(self.app.key(engine_mod.VK_OEM_3, engine_mod.ALT))
        self.assertTrue(self.e.enabled)

        # JIS 配列 + toggle_ctrl_space="auto" では Ctrl+Space をアプリに譲る (補完ショートカット保護)
        engine_mod.key_char = lambda vk, shift: '"' if (vk, shift) == (0x32, True) else None  # JIS 配列
        self.assertFalse(self.app.key(engine_mod.VK_SPACE, engine_mod.CTRL))
        self.assertTrue(self.e.enabled)
        # toggle_ctrl_space="on" なら JIS でも切り替わる
        self.e.settings["toggle_ctrl_space"] = "on"
        self.assertTrue(self.app.key(engine_mod.VK_SPACE, engine_mod.CTRL))
        self.assertFalse(self.e.enabled)

        # 変換=オン / 無変換=オフ (Mac 風)
        self.e.settings["henkan_muhenkan_mode"] = "mac"
        self.assertTrue(self.app.key(engine_mod.VK_CONVERT))
        self.assertTrue(self.e.enabled)
        self.assertTrue(self.app.key(engine_mod.VK_NONCONVERT))
        self.assertFalse(self.e.enabled)

        # 左右 Alt 単押し (LAlt=英字 / RAlt=日本語)
        self.e.settings["alt_tap_mode"] = "alt"
        self.e.handle("1:1", f"TEST\t{engine_mod.VK_RALT}\t{engine_mod.ALT}")
        self.e.handle("1:1", f"MOD_UP\t{engine_mod.VK_RALT}")
        self.assertTrue(self.e.enabled)
        self.e.handle("1:1", f"TEST\t{engine_mod.VK_LALT}\t{engine_mod.ALT}")
        self.e.handle("1:1", f"MOD_UP\t{engine_mod.VK_LALT}")
        self.assertFalse(self.e.enabled)

        # アプリごとのモード記憶 (per_app_mode)
        self.e.settings["per_app_mode"] = True
        self.e.set_enabled(False)  # client 1:1 はオフ
        self.e.handle("2:2", "TEST\t65\t0")  # 新規 client 2:2 は start_on=True でオン
        self.assertTrue(self.e.enabled)
        self.e.handle("1:1", "TEST\t65\t0")  # client 1:1 に戻るとオフを復元
        self.assertFalse(self.e.enabled)

    def test_ctrl_shortcuts_partial_commit_forget_and_undo_commit(self):
        # Ctrl+I でカタカナ (F7)
        self.app.type("tesuto")
        self.app.key(ord("I"), engine_mod.CTRL)
        self.assertEqual(self.app.comp, "テスト")
        self.app.key(engine_mod.VK_RETURN)
        self.assertEqual(self.app.doc, "テスト")

        # Ctrl+BackSpace で確定の取り消し (del_back=3 が返り、入力状態に戻る)
        resp = self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_BACK}\t{engine_mod.CTRL}\t")
        parts = resp.split("\t")
        self.assertEqual((parts[0], parts[2], parts[4]), ("1", "てすと", "3"))
        self.e.reset()

        # 部分確定 (Ctrl+Down): 「きょうはいいてんき」の先頭文節だけ確定し残りは変換継続
        self.app.doc = ""
        self.app.type("kyouhaiitenki ")
        self.app.wait()
        self.assertGreaterEqual(len(self.e.segments), 2)
        first_seg = self.e.segments[0].text
        resp = self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_DOWN}\t{engine_mod.CTRL}\t")
        p = resp.split("\t")
        self.assertEqual(p[1], first_seg)
        self.assertTrue(p[2])  # 残り文節はまだ未確定
        self.e.reset()

        # 覚えた変換の 1 件削除 (Ctrl+Delete)
        self.e.learned["かい"] = {"買": 3}
        self.app.type("kai ")
        self.app.wait()
        idx = self.e.segments[0].cands.index("買")
        self.e.segments[0].idx = idx
        self.app.key(engine_mod.VK_DELETE, engine_mod.CTRL)
        self.assertNotIn("買", self.e.learned.get("かい", {}))
        self.e.reset()

    def test_clause_split_focus_len_and_mouse_actions(self):
        # @haireriah 報告: 「きょうの」-> Space -> Shift+← で「きょう｜の」に分割し、
        # STATE_EX の (caret, focus_len) で注目文節位置と日付候補が出ることを検証
        self.app.type("kyouno ")
        self.app.wait()
        self.app.key(engine_mod.VK_LEFT, engine_mod.SHIFT)
        self.app.wait()
        st = self.e.handle("1:1", "STATE_EX").split("\t")
        self.assertEqual([s.reading for s in self.e.segments], ["きょう", "の"])
        seg0_len = len(self.e.segments[0].text)
        self.assertEqual((int(st[3]), int(st[5])), (0, seg0_len))
        today_slash = datetime.date.today().strftime("%Y/%m/%d")
        self.assertIn(today_slash, self.e.segments[0].cands)

        # CLICK_SEG で 2 文節目に移動 -> caret=seg0_len, focus_len=1
        self.assertEqual(self.e.handle("1:1", "CLICK_SEG\t1"), "1")
        st2 = self.e.handle("1:1", "STATE_EX").split("\t")
        self.assertEqual((int(st2[3]), int(st2[5])), (seg0_len, len(self.e.segments[1].text)))

        # PAGE と CLICK_CAND
        self.e.handle("1:1", "CLICK_SEG\t0")
        if len(self.e.segments[0].cands) > engine_mod.PAGE_SIZE:
            self.assertEqual(self.e.handle("1:1", "PAGE\t1"), "1")
            self.assertEqual(self.e.segments[0].idx, engine_mod.PAGE_SIZE)
        self.assertEqual(self.e.handle("1:1", "CLICK_CAND\t0"), "1")

    def test_reconvert_and_special_candidates(self):
        # 再変換: 漢字まじり文「東京都」から読みを推定して変換状態に入る
        resp = self.e.handle("1:1", "RECONVERT\t東京都\t")
        parts = resp.split("\t")
        self.assertEqual(parts[0], "1")
        self.app.wait()
        self.assertIn("東京都", self.e.segments[0].cands)
        self.e.reset()

        # 郵便番号・数式計算・西暦⇔和暦・Unicode・かな英単語・Shift英語助詞分離・異体字注釈
        self.assertTrue(any("千代田" in c for c, _ in symbols.zipcode_candidates("100-0001")))
        self.assertEqual(symbols.calc_candidates("1280*1.1=")[0][0], "1408")
        self.assertTrue(any("令和8年" == c for c, _ in symbols.era_candidates("2026ねん")))
        self.assertTrue(any("2026年" == c for c, _ in symbols.era_candidates("れいわ8ねん")))
        self.assertEqual(symbols.unicode_candidates("u+301c")[0][0], "〜")
        self.assertTrue(any(c == "Python" for c, _ in symbols.english_candidates("ぱいそん")))
        seg_en = engine_mod.Segment("Pythonwo", ["Pythonwo"])
        self.assertEqual(seg_en.cands[0], "Pythonを")
        seg_var = engine_mod.Segment("たかはし", ["高橋", "髙橋"])
        self.assertIn("異体字", seg_var.note("髙橋"))

    def test_manual_and_oov_user_word_ranking_and_pos_features(self):
        # @haireriah 報告: 手動登録した未知語 (めるたいぷ -> Meltype) が末尾に落ちず 1 位に出ること、
        # 文脈判定で控えめになる場面でも末尾ではなく 2 位に残り、使用回数 USER_FORCE_FREQ 以上で 1 位に昇格すること
        self.e.user_words.add("めるたいぷ", "Meltype", "manual", n=2, pos="固有名詞")
        seg = engine_mod.Segment("めるたいぷを", ["めるたいぷを", "メルタイプを"])
        seg.has_context = True
        self.e.apply_user_word(seg)
        self.assertEqual(seg.cands[0], "Meltypeを")

        # AI 確率で別候補が強く推される文脈でも末尾ではなく 2 位に踏みとどまり、n >= 4 で 1 位になる
        seg2 = engine_mod.Segment("たいし", ["大使", "大志", "太子", "胎脂"])
        seg2.has_context = True
        seg2.ai_saw_user = True
        seg2.probs = {"大使": 0.85, "胎脂": 0.05}
        seg2.user = ("胎脂", 2, "たいし", "胎脂", "")
        seg2.layout()
        self.assertEqual(seg2.cands[:2], ["大使", "胎脂"])  # 末尾ではなく 2 位
        seg2.user = ("胎脂", engine_mod.USER_FORCE_FREQ, "たいし", "胎脂", "")
        seg2.layout()
        self.assertEqual(seg2.cands[0], "胎脂")  # 繰り返し選んだら文脈ありでも 1 位

        # 抑制単語で不要候補が消える
        self.e.user_words.add("てすと", "手スト", "manual", n=2, pos="抑制単語")
        sup = self.e.user_words.suppressed("てすと")
        seg_sup = engine_mod.Segment("てすと", ["テスト", "手スト"], suppressed=sup)
        self.assertNotIn("手スト", seg_sup.cands)

        # 五段動詞の活用展開 (ばぐる -> バグる で登録すると「ばぐった」→「バグった」が出る)
        self.e.user_words.add("ばぐる", "バグる", "manual", n=2, pos="五段動詞")
        seg_v = engine_mod.Segment("ばぐった", ["ばぐった"])
        self.e.apply_user_word(seg_v)
        self.assertEqual(seg_v.cands[0], "バグった")

    def test_ctrl_f7_tray_ipc_secret_mode_suggest_and_live_guard(self):
        # Ctrl+F7: オン時は open_dict を発火し、変換中なら注目文節を prefill に入れる。オフ時は受け取らない
        self.events.clear()
        self.app.type("tesuto ")
        self.app.wait()
        self.assertTrue(self.app.key(engine_mod.VK_F7, engine_mod.CTRL))
        self.assertIn("open_dict", self.events)
        self.assertEqual(self.e.dict_prefill, self.e.segments[0].text)
        self.e.reset()
        self.e.set_enabled(False)
        self.assertFalse(self.e.wants(engine_mod.VK_F7, engine_mod.CTRL))
        self.e.set_enabled(True)

        # タスクバー右クリック IPC (OPEN_DICT / OPEN_SETTINGS / TRAY_MENU / TOGGLE_SETTING)
        self.events.clear()
        self.e.handle("1:1", "OPEN_DICT\tMeltype")
        self.assertEqual(self.e.dict_prefill, "Meltype")
        self.assertIn("open_dict", self.events)
        self.e.handle("1:1", "TRAY_MENU\t120\t340")
        self.assertEqual(self.e.tray_menu_pos, (120, 340))
        self.assertIn("tray_menu", self.events)

        # 予測候補 (Tab で選択 -> Enter で確定)
        self.e.settings["suggest_enabled"] = True
        self.e.user_words.add("ぷろぐらみんぐ", "プログラミング", "manual", n=3)
        self.app.doc = ""
        self.app.type("puro")
        self.assertTrue(any(w == "プログラミング" for w, _ in self.e.suggestions))
        self.app.key(engine_mod.VK_TAB)
        self.assertEqual(self.e.display_text(), self.e.suggestions[0][0])
        self.app.key(engine_mod.VK_RETURN)
        self.assertEqual(self.app.doc, "プログラミング")

        # シークレットモード: 学習辞書を更新せず、自動登録語を隠して手動登録語だけ出す
        self.e.user_words.add("ひみつご", "秘密自動語", "auto", n=3)
        self.e.settings["secret_mode"] = True
        seg_sec = engine_mod.Segment("ひみつご", ["ひみつご"])
        self.e.apply_user_word(seg_sec)
        self.assertNotIn("秘密自動語", seg_sec.cands)
        before_learned = dict(self.e.learned)
        self.app.type("tesuto ")
        self.app.wait()
        self.app.key(engine_mod.VK_RETURN)
        self.assertEqual(self.e.learned, before_learned)
        self.e.settings["secret_mode"] = False

        # ライブ変換の途中自動確定ガード: 28 かな未満の通常文では勝手に先頭確定しない
        self.e.settings["live_conversion"] = True
        self.app.doc = ""
        self.app.type("kyouhaiitenkidesune")
        self.app.wait()
        self.assertEqual(self.app.doc, "")  # まだ確定されていないこと

    def test_standardized_ime_keys_atok_and_macos(self):
        # 1. 予測候補オフ時の未変換 Tab は未変換確定せず通常の変換を開始する
        self.e.settings["suggest_enabled"] = False
        self.app.doc = ""
        self.app.type("tesuto")
        self.app.key(engine_mod.VK_TAB)
        self.app.wait()
        self.assertEqual(self.app.doc, "")
        self.assertIsNotNone(self.e.segments)
        # Shift+変換 で前候補、Delete 単打で変換キャンセル(かなに戻る)、Ctrl+Enter で全文確定
        c0, c1 = self.e.segments[0].cands[0], self.e.segments[0].cands[1]
        self.app.key(engine_mod.VK_CONVERT)
        self.assertEqual(self.e.segments[0].text, c1)
        self.app.key(engine_mod.VK_CONVERT, engine_mod.SHIFT)
        self.assertEqual(self.e.segments[0].text, c0)
        self.app.key(engine_mod.VK_DELETE)
        self.assertIsNone(self.e.segments)
        self.assertEqual(self.e.romaji.kana, "てすと")
        # 未変換中の Ctrl+← / Ctrl+→ で先頭 / 末尾へ移動、Ctrl+BackSpace で 1 文字削除
        self.app.key(engine_mod.VK_LEFT, engine_mod.CTRL)
        self.assertEqual(self.e.romaji.cursor, 0)
        self.app.key(engine_mod.VK_RIGHT, engine_mod.CTRL)
        self.assertEqual(self.e.romaji.cursor, 3)
        self.app.key(engine_mod.VK_BACK, engine_mod.CTRL)
        self.assertEqual(self.e.romaji.kana, "てす")
        self.app.key(engine_mod.VK_RETURN, engine_mod.CTRL)
        self.assertEqual(self.app.doc, "てす")

        # 2. ATOK 風プリセット: ←/→ 単打で文節伸縮、Shift+←/→ で文節移動、Shift+Space で次候補、↓ で部分確定
        self.e.settings["keymap_preset"] = "atok"
        self.app.doc = ""
        self.app.type("kyouhaishaniiku ")
        self.app.wait()
        self.assertEqual([s.reading for s in self.e.segments], ["きょうは", "いしゃに", "いく"])
        self.app.key(engine_mod.VK_LEFT)  # ATOK の ← 単打 = 文節縮小
        self.app.wait()
        self.assertEqual([s.reading for s in self.e.segments][:2], ["きょう", "はいしゃに"])
        self.app.key(engine_mod.VK_RIGHT, engine_mod.SHIFT)  # ATOK の Shift+→ = 注目文節移動
        self.assertEqual(self.e.focus, 1)
        self.app.key(engine_mod.VK_LEFT, engine_mod.CTRL)  # Ctrl+← = 先頭文節へ
        self.assertEqual(self.e.focus, 0)
        seg0_c1 = self.e.segments[0].cands[1]
        self.app.key(engine_mod.VK_SPACE, engine_mod.SHIFT)  # ATOK の Shift+Space = 次候補
        self.assertEqual(self.e.segments[0].text, seg0_c1)
        resp = self.e.handle("1:1", f"KEY_EX\t{engine_mod.VK_DOWN}\t0\t")  # ATOK の ↓ = 部分確定
        self.assertEqual(resp.split("\t")[1], seg0_c1)
        self.assertIsNotNone(self.e.segments)
        self.e.reset()

        # 3. Mac 風プリセット: 変換中も Ctrl+K でカタカナ・Ctrl+J でひらがな、Ctrl+I / Ctrl+O で文節伸縮
        self.e.settings["keymap_preset"] = "macos"
        self.app.doc = ""
        self.app.type("kyouhaishaniiku ")
        self.app.wait()
        self.app.key(ord("K"), engine_mod.CTRL)
        self.assertEqual(self.e.segments[0].text, "キョウハ")
        self.app.key(ord("J"), engine_mod.CTRL)
        self.assertEqual(self.e.segments[0].text, "きょうは")
        self.app.key(ord("I"), engine_mod.CTRL)  # Mac 風の Ctrl+I = 文節縮小
        self.app.wait()
        self.assertEqual(self.e.segments[0].reading, "きょう")
        self.app.key(ord("O"), engine_mod.CTRL)  # Mac 風の Ctrl+O = 文節伸長
        self.app.wait()
        self.assertEqual(self.e.segments[0].reading, "きょうは")
        self.e.reset()
        self.e.settings["keymap_preset"] = "google"


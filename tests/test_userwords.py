"""分割入力で組み立てた語の検出(userwords.Assembler)と登録した語の保存。Windows でなくても動く。"""
import itertools
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner.converter import FUNCTION_WORDS  # noqa: E402
from exner.userwords import Assembler, UserWords, assemble_segments, pieces_read, reading_fits, suffix_reading_ok, word_reads  # noqa: E402


def conv(text, *segs, t=0.0):
    return {"text": text, "kind": "convert", "segs": list(segs), "t": t}


class AssemblerTest(unittest.TestCase):
    def setUp(self):
        self.got = []
        self.a = Assembler(lambda r, w: self.got.append((r, w)), clock=lambda: 0.0)

    def test_a_tai_shi(self):
        # たいし→対し を消す、胎児→胎、脂肪→脂 で 胎脂。次の確定(かな)で終わる
        self.a.observe("c", conv("対し", ("たいし", "対し"), t=1), 2, 0, "本文")
        self.a.observe("c", conv("胎児", ("たいじ", "胎児"), t=5), 1, 0, "本文胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪"), t=9), 1, 0, "本文胎脂")
        self.assertEqual(self.got, [])
        self.a.observe("c", {"text": "が", "kind": "kana", "segs": [], "t": 12}, 0, 0, "本文胎脂が")
        self.assertEqual(self.got, [("たいし", "胎脂")])

    def test_a_after_cancelled_conversion(self):
        # 変換して確定せずに消した(子葉)、視覚→視、葉っぱ→葉 で 視葉
        self.a.abandoned("c", "しよう", "子葉")
        self.a.observe("c", conv("視覚", ("しかく", "視覚")), 1, 0, "視")
        self.a.observe("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2, 0, "視葉")
        self.a.observe("c", conv("を見る", ("をみる", "を見る")), 0, 0, None)
        self.assertEqual(self.got, [("しよう", "視葉")])

    def test_a_after_kana_commit_deleted(self):
        # たいし をかなのまま確定して全部消した、胎児→胎、脂肪→胎脂
        self.a.observe("c", {"text": "たいし", "kind": "kana", "segs": [], "t": 0}, 3, 0, "")
        self.a.observe("c", conv("胎児", ("たいじ", "胎児")), 1, 0, "胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪")), 1, 0, "胎脂")
        self.a.finish("c")
        self.assertEqual(self.got, [("たいし", "胎脂")])

    def test_a_survives_looking_at_candidates(self):
        # 組み立ての途中で かく→各 を変換して消しても続ける
        self.a.abandoned("c", "しよう", "子葉")
        self.a.observe("c", conv("視覚", ("しかく", "視覚")), 1, 0, "視")
        self.a.abandoned("c", "かく", "各")
        self.a.observe("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2, 0, "視葉")
        self.a.finish("c")
        self.assertEqual(self.got, [("しよう", "視葉")])

    def test_early_registers_loose_reading_once(self):
        self.a.abandoned("c", "しよう", "使用")
        self.a.observe("c", conv("視覚", ("しかく", "視覚")), 1, 0, "視")
        self.assertTrue(self.a.early("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2))
        self.assertFalse(self.a.early("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2))
        self.a.observe("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2, 0, "視葉")
        self.a.finish("c")
        self.assertEqual(self.got, [("しよう", "視葉")])

    def test_early_word_is_replaced_by_the_longer_one(self):
        # 早めに登録した語が、組み立てが続いてもっと長い語になったら入れ替える
        dropped = []
        self.a.on_replaced = lambda r, w: dropped.append((r, w))
        self.a.abandoned("c", "しようか", "使用か")
        self.a.observe("c", conv("視覚", ("しかく", "視覚")), 1, 0, "視")
        self.assertFalse(self.a.early("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2))  # 読みが余っている
        self.a.observe("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2, 0, "視葉")
        self.a.chain["c"]["early"] = ("しようか", "視葉")
        self.a.observe("c", conv("科学", ("かがく", "科学")), 1, 0, "視葉科")
        self.a.finish("c")
        self.assertEqual(dropped, [("しようか", "視葉")])
        self.assertEqual(self.got, [("しようか", "視葉科")])

    def test_mistyped_reading_is_not_used(self):
        # 打ち間違えて消した読み(たいい・たし など)ではなく、組み立てた語の読み(たいし)で覚える。消した順によらない
        taiji, sibou = conv("胎児", ("たいじ", "胎児")), conv("脂肪", ("しぼう", "脂肪"))

        def assemble(typed, whole):
            self.got.clear()
            for r in typed:
                self.a.abandoned("c", r, "大意", keep_chain=False)
            self.a.observe("c", taiji, 1, 0, "胎")
            now = self.a.ready("c", sibou, 1) or self.a.early("c", sibou, 1)
            self.a.observe("c", sibou, *((4, 0, "", 1) if whole else (1, 0, "胎脂")))
            self.a.finish("c")
            return now

        wrong = ["たいい", "たし", "たいしい", "たす"]
        for n in range(1, 4):
            for typed in itertools.permutations(["たいし"] + wrong, n):
                for whole in (False, True):
                    with self.subTest(typed=typed, whole=whole):
                        now = assemble(typed, whole)
                        self.assertEqual(set(self.got), {("たいし", "胎脂")} if "たいし" in typed else set())
                        self.assertEqual(now, "たいし" in typed)

    def test_reading_missing_from_the_kanji_table(self):
        # 残した字の読みが表に無くても、消した字の読みから切れ目が分かれば覚える(心臓→心 は しん)
        self.assertTrue(pieces_read("しんう", [("心", "しんぞう", True, "臓"), ("雨", "う", False, "")]))
        self.assertFalse(pieces_read("たし", [("胎", "たいじ", True, "児"), ("脂", "しぼう", True, "肪")]))

    def test_word_reads(self):
        for w, r in (("胎脂", "たいし"), ("視葉", "しよう"), ("脆弱", "ぜいじゃく"), ("血管", "けっかん"), ("三階", "さんがい")):
            self.assertTrue(word_reads(w, r), w)
        self.assertFalse(word_reads("胎脂", "たいい"))
        self.assertFalse(word_reads("視葉", "しようか"))

    def test_early_waits_while_the_reading_is_left_over(self):
        self.a.abandoned("c", "しんぞうけっかん", "心臓血管")
        self.a.observe("c", conv("新聞", ("しんぶん", "新聞")), 1, 0, "新")
        self.assertFalse(self.a.early("c", conv("造花", ("ぞうか", "造花")), 1))
        self.assertEqual(self.got, [])

    def test_converting_the_reading_finishes(self):
        self.a.abandoned("c", "たいし", "対し")
        self.a.observe("c", conv("胎児", ("たいじ", "胎児")), 1, 0, "胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪")), 1, 0, "胎脂")
        self.a.converting("c", "しぼう")
        self.assertEqual(self.got, [])
        self.a.converting("c", "たいし")
        self.assertEqual(self.got, [("たいし", "胎脂")])

    def test_a_not_started_by_retyping_same_reading(self):
        # 資格 を消して 視覚→視、葉っぱ→葉: しかく を打ち直しただけなので しかく→視葉 にはしない
        self.a.observe("c", conv("資格", ("しかく", "資格")), 2, 0, "")
        self.a.observe("c", conv("視覚", ("しかく", "視覚")), 1, 0, "視")
        self.a.observe("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2, 0, "視葉")
        self.a.finish("c")
        self.assertEqual(self.got, [])

    def test_a_uses_an_earlier_deleted_reading(self):
        # しよう を変換して消す、資格 を確定して消す、視覚→視、かく→各 を見て消す、葉っぱ→葉: しよう→視葉
        self.a.abandoned("c", "しよう", "子葉")
        self.a.observe("c", conv("資格", ("しかく", "資格")), 2, 0, "")
        self.a.observe("c", conv("視覚", ("しかく", "視覚")), 1, 0, "視")
        self.a.abandoned("c", "かく", "各")
        self.a.observe("c", conv("葉っぱ", ("はっぱ", "葉っぱ")), 2, 0, "視葉")
        self.a.converting("c", "しよう")
        self.assertEqual(self.got, [("しよう", "視葉")])

    def test_a_assembled_then_deleted_whole(self):
        # 胎児→胎、脂肪→脂 で止めて確かめ、胎脂 ごと全部消す(BS 4、1 回目のあとで手を止めた)
        self.a.abandoned("c", "たいし", "対し")
        self.a.observe("c", conv("胎児", ("たいじ", "胎児")), 1, 0, "胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪")), 4, 0, "", bs_first=1)
        self.assertEqual(self.got, [("たいし", "胎脂")])

    def test_deleting_without_pause_is_not_a_step(self):
        self.a.abandoned("c", "たいし", "対し")
        self.a.observe("c", conv("胎児", ("たいじ", "胎児")), 1, 0, "胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪")), 4, 0, "")
        self.assertEqual(self.got, [])

    def test_a_needs_matching_start(self):
        # 消した読み(じっさいの)と、組み立ての頭(図上→ず)が合わない: 別の作業とみなす
        self.a.abandoned("c", "じっさいの", "実際の")
        self.a.observe("c", conv("図上", ("ずじょう", "図上")), 1, 0, "図")
        self.a.observe("c", conv("上", ("うえ", "上")), 0, 0, None)
        self.assertEqual(self.got, [])

    def test_a_too_old(self):
        self.a.abandoned("c", "たいし", "対し")
        self.a.failed["c"] = [("たいし", "対し", -100.0)]
        self.a.observe("c", conv("胎児", ("たいじ", "胎児")), 1, 0, "胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪")), 1, 0, "胎脂")
        self.a.observe("c", conv("と", ("と", "と")), 0, 0, None)
        self.assertEqual(self.got, [])

    def test_b_replace_last_kanji(self):
        self.a.observe("c", conv("第一項", ("だいいっこう", "第一項")), 1, 0, "第一")
        self.a.observe("c", conv("稿", ("こう", "稿")), 0, 0, None)
        self.assertEqual(self.got, [("だいいっこう", "第一稿")])

    def test_pieces_learning_is_undone(self):
        # 部品にした確定で覚えた変換(こう→稿)は、組み立てが分かったら元に戻してもらう(こういう→稿いう を防ぐ)
        undone = []
        a = Assembler(lambda r, w: None, clock=lambda: 0.0, on_pieces=undone.extend)
        c1 = conv("第一項", ("だいいっこう", "第一項"))
        c1["learned"] = [("だいいっこう", None)]
        c2 = conv("稿", ("こう", "稿"))
        c2["learned"] = [("こう", {"項": 1})]
        a.observe("c", c1, 1, 0, "第一")
        a.observe("c", c2, 0, 0, None)
        self.assertEqual(undone, [("だいいっこう", None), ("こう", {"項": 1})])

    def test_pieces_learning_kept_when_not_assembled(self):
        undone = []
        a = Assembler(lambda r, w: None, clock=lambda: 0.0, on_pieces=undone.extend)
        c = conv("稿", ("こう", "稿"))
        c["learned"] = [("こう", None)]
        a.observe("c", c, 0, 0, None)
        self.assertEqual(undone, [])

    def test_a_pieces_learning_includes_deleted_commit(self):
        undone = []
        a = Assembler(lambda r, w: None, clock=lambda: 0.0, on_pieces=undone.extend)
        c0 = conv("対し", ("たいし", "対し"))
        c0["learned"] = [("たいし", None)]
        a.observe("c", c0, 2, 0, "")
        a.observe("c", conv("胎児", ("たいじ", "胎児")), 1, 0, "胎")
        c2 = conv("脂肪", ("しぼう", "脂肪"))
        c2["learned"] = [("しぼう", {"死亡": 2})]
        a.observe("c", c2, 1, 0, "胎脂")
        a.observe("c", {"text": "が", "kind": "kana", "segs": []}, 0, 0, "胎脂が")
        self.assertEqual(undone, [("たいし", None), ("しぼう", {"死亡": 2})])

    def test_b_with_previous_kanji_segment(self):
        self.a.observe("c", conv("小脳各", ("しょうのう", "小脳"), ("かく", "各")), 1, 0, "これって小脳")
        self.a.observe("c", conv("核", ("かく", "核")), 0, 0, "これって小脳核")
        self.assertEqual(self.got, [("しょうのうかく", "小脳核")])

    def test_b_trimmed_piece(self):
        self.a.observe("c", conv("村田健", ("むらたけん", "村田健")), 1, 0, "村田")
        self.a.observe("c", conv("研究室", ("けんきゅうしつ", "研究室")), 2, 0, "村田研")
        self.assertEqual(self.got, [("むらたけん", "村田研")])

    def test_b_reading_must_fit(self):
        # 発現→発 + 気: き は はつげん の末尾にならない
        self.a.observe("c", conv("発現", ("はつげん", "発現")), 1, 0, "発")
        self.a.observe("c", conv("気", ("き", "気")), 0, 0, None)
        self.assertEqual(self.got, [])

    def test_ordinary_editing_is_ignored(self):
        self.a.observe("c", conv("読んで", ("よんで", "読んで")), 2, 0, "読")
        self.a.observe("c", conv("呼んで", ("よんで", "呼んで")), 0, 0, None)
        self.a.observe("c", conv("ありがとう", ("ありがとう", "ありがとう")), 3, 0, "あり")
        self.a.observe("c", conv("ます", ("ます", "ます")), 0, 0, None)
        self.assertEqual(self.got, [])

    def test_other_edits_or_mismatched_doc_stop(self):
        self.a.observe("c", conv("第一項", ("だいいっこう", "第一項")), 1, 1, "第一")  # Delete も押した
        self.a.observe("c", conv("稿", ("こう", "稿")), 0, 0, None)
        self.a.observe("c", conv("第一項", ("だいいっこう", "第一項")), 1, 0, "別の文")  # 文章が合わない
        self.a.observe("c", conv("稿", ("こう", "稿")), 0, 0, None)
        self.assertEqual(self.got, [])

    def test_clients_are_separate(self):
        self.a.observe("c", conv("第一項", ("だいいっこう", "第一項")), 1, 0, "第一")
        self.a.observe("d", conv("稿", ("こう", "稿")), 0, 0, None)
        self.assertEqual(self.got, [])

    def test_suffix_reading(self):
        self.assertTrue(suffix_reading_ok("だいいっこう", [("こう", False)]))
        self.assertTrue(suffix_reading_ok("むらたけん", [("けんきゅうしつ", True)]))
        self.assertFalse(suffix_reading_ok("はつげん", [("き", False)]))
        self.assertFalse(suffix_reading_ok("こう", [("こう", False)]))  # 頭の漢字の読みが残らない
        self.assertTrue(reading_fits("さいこう", [("さい", False), ("こう", False)]))
        self.assertTrue(reading_fits("たいし", [("たい", False), ("しぼう", True)]))

    def test_a_split_without_backspace(self):
        # さいこう→最高 を消す、さい→再(BS なし) + こう→校(BS なし) で 再校
        self.a.observe("c", conv("最高", ("さいこう", "最高"), t=1), 2, 0, "")
        self.a.observe("c", conv("再", ("さい", "再"), t=4), 0, 0, "再")
        self.a.observe("c", conv("校", ("こう", "校"), t=7), 0, 0, "再校")
        self.assertEqual(self.got, [("さいこう", "再校")])

    def test_a_three_pieces_without_backspace(self):
        # 3 つに分けて BS なしで確定しても途中で切れずに最後までつなぐ
        self.a.abandoned("c", "しょうのうかく", "小脳各")
        self.a.observe("c", conv("小", ("しょう", "小"), t=2), 0, 0, "小")
        self.a.observe("c", conv("脳", ("のう", "脳"), t=4), 0, 0, "小脳")
        self.assertEqual(self.got, [])
        self.a.observe("c", conv("核", ("かく", "核"), t=6), 0, 0, "小脳核")
        self.assertEqual(self.got, [("しょうのうかく", "小脳核")])

    def test_a_mixed_untouched_and_trimmed(self):
        # 1 文字目は単漢字でそのまま確定(たい→胎)、2 文字目は熟語の後ろを消す(脂肪→脂)
        self.a.observe("c", conv("大使", ("たいし", "大使"), t=1), 2, 0, "")
        self.a.observe("c", conv("胎", ("たい", "胎"), t=3), 0, 0, "胎")
        self.a.observe("c", conv("脂肪", ("しぼう", "脂肪"), t=6), 1, 0, "胎脂")
        self.a.finish("c")
        self.assertEqual(self.got, [("たいし", "胎脂")])

    def test_a_unrelated_untouched_commits_are_ignored(self):
        # 消したあとで別の文(昨日 + 教育)を普通に打っただけでは登録しない
        self.a.abandoned("c", "きょうは", "今日は")
        self.a.observe("c", conv("昨日", ("きのう", "昨日"), t=2), 0, 0, "昨日")
        self.a.observe("c", conv("教育", ("きょういく", "教育"), t=5), 0, 0, "昨日教育")
        self.a.finish("c")
        self.assertEqual(self.got, [])

    def test_a_kun_reading_assembly(self):
        # 訓読みの語から送り仮名を消して組み立てる(ぜいじゃく → 脆い→脆 + 弱い→弱)
        self.a.abandoned("c", "ぜいじゃく", "ぜい弱")
        self.a.observe("c", conv("脆い", ("もろい", "脆い"), t=3), 1, 0, "脆")
        self.a.observe("c", conv("弱い", ("よわい", "弱い"), t=6), 1, 0, "脆弱")
        self.a.finish("c")
        self.assertEqual(self.got, [("ぜいじゃく", "脆弱")])

    def test_c_assemble_segments(self):
        # 手で区切り直した: さい|こう → 再|校
        self.assertEqual(
            assemble_segments([("さい", "再", "歳", True), ("こう", "校", "項", True)], True, FUNCTION_WORDS),
            [("さいこう", "再校", [0, 1])],
        )
        # 分かれた単漢字の文節を選び直した(助詞つきも含む): むらた|けんの → 村田|研の
        self.assertEqual(
            assemble_segments([("むらた", "村田", "村田", False), ("けんの", "研の", "健の", True)], False, FUNCTION_WORDS),
            [("むらたけん", "村田研", [0, 1])],
        )
        # 2 字以上の自立語どうしの並び(昨日|東京に)や、選び直していない変換、漢数字だけの並びは登録しない
        self.assertEqual(
            assemble_segments([("きのう", "昨日", "機能", True), ("とうきょうに", "東京に", "東京に", False)],
                              False, FUNCTION_WORDS),
            [],
        )
        self.assertEqual(
            assemble_segments([("むらた", "村田", "村田", False), ("けん", "健", "健", False)], False, FUNCTION_WORDS),
            [],
        )
        self.assertEqual(
            assemble_segments([("じゅう", "十", "十", False), ("に", "二", "二", True)], True, FUNCTION_WORDS),
            [],
        )


class UserWordsTest(unittest.TestCase):
    def test_add_bump_remove_and_reload(self):
        path = os.path.join(tempfile.mkdtemp(), "user_words.json")
        u = UserWords(path)
        u.add("たいし", "胎脂")
        self.assertEqual(u.lookup("たいし"), [("胎脂", 1)])
        u.bump("たいし", "胎脂")
        u.add("しよう", "視葉", "manual", n=2)
        u2 = UserWords(path)
        self.assertEqual(u2.lookup("たいし"), [("胎脂", 2)])
        self.assertEqual({(r, w) for r, w, _ in u2.items()}, {("たいし", "胎脂"), ("しよう", "視葉")})
        u2.remove("たいし", "胎脂")
        self.assertEqual(UserWords(path).lookup("たいし"), [])


if __name__ == "__main__":
    unittest.main()

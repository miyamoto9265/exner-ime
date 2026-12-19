"""分割入力で組み立てた語の検出(userwords.Assembler)と登録した語の保存。Windows でなくても動く。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner.userwords import Assembler, UserWords, suffix_reading_ok  # noqa: E402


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

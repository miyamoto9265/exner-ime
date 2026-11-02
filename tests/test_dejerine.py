import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from dejerine import sources, text as T  # noqa: E402
from dejerine.build import split_of  # noqa: E402


class Sentences(unittest.TestCase):
    def test_brackets(self):
        self.assertEqual(T.sentences("彼は「行く。待ってて。」と言った。私も行く。"),
                         ["彼は「行く。待ってて。」と言った。", "私も行く。"])

    def test_closing_after_end(self):
        self.assertEqual(T.sentences("「本当？」「うん。」それで終わり。"), ["「本当？」", "「うん。」それで終わり。"])

    def test_newline_and_unclosed(self):
        self.assertEqual(T.sentences("見出し\n本文（閉じない。次の行。"), ["見出し", "本文（閉じない。次の行。"])
        long_open = "（" + "あ" * 500 + "。" + "い。"
        self.assertEqual(len(T.sentences(long_open)), 2)


class Normalize(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(T.normalize("# 見出し\r\n​本文  \n\n\n\n終わり"), "見出し\n本文\n\n終わり")

    def test_keeps_width(self):
        self.assertEqual(T.normalize("ＡＢＣ１２３ｶﾅ"), "ＡＢＣ１２３ｶﾅ")


class Contamination(unittest.TestCase):
    def test_drop_sentence(self):
        banned = np.unique(T.ngram_hashes(T.codepoints("評価に使う大事な文がここにあります。"), 13, mix=False))
        text = "前の文です。評価に使う大事な文がここにあります。後ろの文です。"
        out, n = T.drop_contaminated(text, banned, 13)
        self.assertEqual((out, n), ("前の文です。後ろの文です。", 1))
        self.assertEqual(T.drop_contaminated("関係のない文です。", banned, 13), ("関係のない文です。", 0))


class MinHash(unittest.TestCase):
    def test_near_duplicates_share_a_band(self):
        mh = T.MinHasher(1)
        a = "今日は朝から雨が降っていたので、駅まで歩いて行くのをやめてバスに乗ることにした。" * 3
        b = a.replace("バス", "タクシー", 1)
        c = "全く別の話題として、昨日読んだ本の感想を書いておきたいと思う。とても面白かった。" * 3
        self.assertTrue((mh.bands_of(a) == mh.bands_of(b)).any())
        self.assertFalse((mh.bands_of(a) == mh.bands_of(c)).any())


class Kokkai(unittest.TestCase):
    def test_keeps_speeches(self):
        raw = "令和元年\n　　　出席委員\n　　　　山田君\n—————————————\n" \
              "○委員長（山田君）　これより会議を開きます。\n　続けて述べます。\n　　　　午後一時散会"
        self.assertEqual(sources.clean_kokkai(raw), "○委員長（山田君）　これより会議を開きます。\n　続けて述べます。")


class Split(unittest.TestCase):
    def test_stable(self):
        self.assertEqual(split_of("wikipedia:東京", 0.001), split_of("wikipedia:東京", 0.001))
        splits = [split_of(f"x:{i}", 0.01) for i in range(20000)]
        self.assertAlmostEqual(splits.count("test") / len(splits), 0.01, delta=0.003)


if __name__ == "__main__":
    unittest.main()

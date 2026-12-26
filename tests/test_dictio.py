"""ユーザー辞書の読み込み・書き出し(dictio)。Windows でなくても動く。実在の辞書は使わず、ここで作った語だけで確かめる。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import dictio  # noqa: E402
from exner.userwords import UserWords  # noqa: E402

GOOGLE = "# 注記\nえくすなー\tExner\t固有名詞\t\nてすと\t試験\t名詞\tコメント\n\nだめ\t駄目\t抑制単語\t\n"
MSIME = ("!Microsoft IME Dictionary Tool\r\n!Version:\r\n!Format:WORDLIST\r\n\r\n"
         "かお\t(^_^)\t顔文字\r\nトウキョウ\t東京\t地名その他\r\n")


class DictIOTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.words = UserWords(os.path.join(self.d, "user_words.json"))

    def write(self, name, data):
        p = os.path.join(self.d, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_google_utf8_and_suppressed_words(self):
        text = GOOGLE + "さじぇすと\t除外\tサジェストのみ\t\n"
        res = dictio.import_file(self.write("g.txt", text.encode("utf-8")), self.words)
        self.assertEqual((res.added, res.existing, res.skipped, res.broken), (3, 0, 1, 0))
        self.assertEqual(self.words.lookup("えくすなー"), [("Exner", 2)])
        self.assertEqual(self.words.how("てすと", "試験"), "manual")
        self.assertEqual(self.words.lookup("だめ"), [])  # 抑制単語は変換候補の lookup には出さない
        self.assertEqual(self.words.suppressed("だめ"), {"駄目"})  # 抑制単語集合として機能する
        self.assertEqual(self.words.lookup("さじぇすと"), [])

    def test_msime_utf16_and_katakana_reading(self):
        res = dictio.import_file(self.write("m.txt", b"\xff\xfe" + MSIME.encode("utf-16-le")), self.words)
        self.assertEqual(res.added, 2)
        self.assertEqual(self.words.lookup("とうきょう"), [("東京", 2)])
        self.assertEqual(self.words.lookup("かお"), [("(^_^)", 2)])

    def test_encodings(self):
        for data in (GOOGLE.encode("utf-8-sig"), GOOGLE.encode("cp932"), GOOGLE.encode("utf-16-le"),
                     GOOGLE.encode("utf-16-be"), GOOGLE.encode("utf-16")):
            self.assertEqual(dictio.parse(dictio.decode(data))[0][0], ("えくすなー", "Exner", "固有名詞"))

    def test_existing_and_duplicates_are_not_added_twice(self):
        self.words.add("てすと", "試験", "auto")
        text = GOOGLE + "えくすなー\tExner\t名詞\n"
        res = dictio.import_file(self.write("g.txt", text.encode("utf-8")), self.words)
        self.assertEqual((res.added, res.existing), (2, 2))
        self.assertEqual(self.words.how("てすと", "試験"), "auto")  # 元の登録はそのまま
        self.assertEqual(self.words.lookup("てすと"), [("試験", 1)])
        self.assertIn("2 語は登録済み", res.message())

    def test_broken_lines(self):
        text = "ひとつだけ\n\tからのよみ\t名詞\nよみ\t\t名詞\nabc\tABC\t名詞\nよみ\t語\n"
        entries, res = dictio.parse(text)
        self.assertEqual(entries, [("よみ", "語", "")])  # 品詞のない 2 列の行は読む
        self.assertEqual((res.broken, res.skipped), (3, 1))  # abc は読みがひらがなでない

    def test_symbol_reading(self):
        entries, res = dictio.parse("・・・\t…\t記号\n()\t（）\t記号\n")
        self.assertEqual(entries, [("・・・", "…", "記号"), ("（）", "（）", "記号")])
        self.assertEqual(res.skipped, 0)

    def test_nothing_to_import(self):
        with self.assertRaises(dictio.DictFormatError):
            dictio.import_file(self.write("e.txt", "# 空\n".encode("utf-8")), self.words)

    def test_verb_conjugation_and_export_roundtrip(self):
        dictio.import_file(self.write("g.txt", (GOOGLE + MSIME).encode("utf-8")), self.words)
        self.words.add("じどう", "自動語", "auto")
        self.words.add("ばぐる", "バグる", "manual", pos="五段動詞")
        self.assertEqual(self.words.lookup("ばぐった"), [("バグった", 1)])
        self.assertEqual(self.words.lookup("ばぐらない"), [("バグらない", 1)])
        out = os.path.join(self.d, "out.txt")
        self.assertEqual(dictio.export_file(out, self.words), 7)
        with open(out, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        text = raw[2:].decode("utf-16-le")
        self.assertTrue(text.startswith("!Microsoft IME Dictionary Tool\r\n"))
        self.assertIn("とうきょう\t東京\t地名その他\r\n", text)
        self.assertIn("えくすなー\tExner\t固有名詞\r\n", text)
        self.assertIn("じどう\t自動語\t名詞\r\n", text)
        self.assertIn("だめ\t駄目\t抑制単語\r\n", text)
        self.assertIn("ばぐる\tバグる\t動詞ラ行五段\r\n", text)
        self.assertNotIn("\t2", text)  # 回数は書かない
        # 書き出したものを別の辞書に読み込むと同じ語・品詞がそろう
        other = UserWords(os.path.join(self.d, "other.json"))
        res = dictio.import_file(out, other)
        self.assertEqual(res.added, 7)
        self.assertEqual({(r, w) for r, w, _ in other.items()}, {(r, w) for r, w, _ in self.words.items()})
        self.assertEqual(other.suppressed("だめ"), {"駄目"})
        self.assertEqual(other.lookup("ばぐった"), [("バグった", 2)])


if __name__ == "__main__":
    unittest.main()

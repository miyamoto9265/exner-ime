import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from exner import dictfix  # noqa: E402
from exner.converter import Converter  # noqa: E402
from exner.lattice import LatticeBuilder  # noqa: E402


class DictFixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lattice = LatticeBuilder()
        cls.converter = Converter()

    def words(self, reading, s, e):
        return {w for a, b, w, _ in self.lattice.build(reading) if (a, b) == (s, e)}

    def test_added_words_are_in_the_lattice(self):
        self.assertIn("牌", self.words("はい", 0, 2))
        self.assertIn("高次", self.words("よりこうじな", 2, 5))

    def test_added_word_keeps_the_cheapest_cost_of_its_span(self):
        edges = self.lattice.build("こうじ")
        cheapest = min(c for s, e, w, c in edges if (s, e) == (0, 3) and w != "高次")
        self.assertEqual([c for s, e, w, c in edges if (s, e, w) == (0, 3, "高次")], [cheapest])

    def test_blocked_okurigana(self):
        self.assertFalse({w for w in self.words("おこなって", 0, 4) if w.startswith("行な")})
        self.assertIn("行っ", self.words("おこなって", 0, 4))
        self.assertNotIn("行なった", self.converter.candidates("おこなった"))

    def test_added_words_come_after_dictionary_candidates(self):
        cands = self.converter.candidates("はい")
        self.assertEqual(cands[0], "はい")
        self.assertIn("牌", cands)

    def test_blocked_only_with_its_reading(self):
        self.assertFalse(dictfix.blocked("いって", "行って"))
        self.assertTrue(dictfix.blocked("おこなって", "行なって"))


if __name__ == "__main__":
    unittest.main()

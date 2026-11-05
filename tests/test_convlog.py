"""変換の記録 (convlog.py とエンジンのつなぎ)。Windows でなくても動く。"""
import json
import os
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
sys.modules.setdefault("MeCab", types.ModuleType("MeCab"))  # 変換は偽物を使うので MeCab は要らない

from exner import engine as engine_mod  # noqa: E402
from exner.convlog import ConvLog, key_name  # noqa: E402

VK = {c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"}


class FakeConverter:
    TABLE = {"きょうは": ["今日は", "京は", "きょうは"], "あめ": ["雨", "飴", "あめ"], "あ": ["亜", "あ"], "め": ["目", "め"]}

    def convert(self, readings, auto=True):
        if auto and len(readings) == 1 and readings[0] == "きょうはあめ":
            readings = ["きょうは", "あめ"]
        return [(r, list(self.TABLE.get(r, [r]))) for r in readings]


class FakeSettings(dict):
    def __getitem__(self, k):
        return self.get(k, {"ai_enabled": False, "start_on": True}.get(k))

    def __setitem__(self, k, v):
        dict.__setitem__(self, k, v)


class ConvLogTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        engine_mod.DICT_PATH = os.path.join(self.dir, "user_dict.json")
        self.log = ConvLog(directory=os.path.join(self.dir, "convlog"))
        self.e = engine_mod.Engine(FakeConverter(), FakeSettings(), lambda what: None, convlog=self.log)

    def records(self):
        self.log.flush()
        out = []
        d = os.path.join(self.dir, "convlog")
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            with open(os.path.join(d, name), encoding="utf-8") as f:
                out += [json.loads(line) for line in f]
        return out

    def key(self, vk, mods=0, doc="", client="100:1"):
        self.e.handle(client, f"TEST\t{vk}\t{mods}")
        if self.e.wants(vk, mods):
            self.e.handle(client, f"KEY\t{vk}\t{mods}\t{doc}")

    def type(self, s, doc=""):
        for i, c in enumerate(s):
            self.key(VK[c], doc=doc if i == 0 else "")

    def wait(self):
        for _ in range(100):
            if self.e.segments is not None and not self.e.waiting:
                return
            time.sleep(0.01)

    def test_convert_then_fix(self):
        self.type("kyouhaame", doc="昨日は晴れ。")
        self.key(engine_mod.VK_SPACE)
        self.wait()
        self.key(engine_mod.VK_RIGHT)
        self.key(engine_mod.VK_SPACE)  # 2つ目の文節を「飴」に選び直す
        self.key(engine_mod.VK_RETURN)
        self.assertEqual(self.records(), [])  # 確定後の手直しを待っている
        self.key(engine_mod.VK_BACK)
        self.key(engine_mod.VK_BACK)
        self.type("a", doc="昨日は晴れ。今日は")  # 次の打ち始め: 文書から「飴」が消えている
        recs = self.records()
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual(r["kind"], "convert")
        self.assertEqual(r["commit"], "今日は飴")
        self.assertEqual(r["reading"], "きょうはあめ")
        self.assertEqual(r["ctx"], "昨日は晴れ。")
        self.assertEqual(r["ctx_src"], "doc")
        self.assertEqual(r["convs"][0]["out"], ["きょうは", "あめ"])
        self.assertEqual([s["rank"] for s in r["segs"]], [0, 1])
        self.assertEqual(r["segs"][1]["mozc"], ["雨", "飴", "あめ"])
        self.assertTrue(r["segs"][1]["touched"])
        self.assertEqual(r["keys"][:3], ["k", "y", "o"])
        self.assertEqual(r["keys"][-3:], ["R", "SP", "ENT"])
        self.assertEqual(r["after"]["bs"], 2)
        self.assertEqual(r["after"]["keys"], ["BS", "BS"])
        self.assertFalse(r["after"]["kept"])
        self.assertEqual(r["after"]["end"], "next")

    def test_resegment(self):
        self.type("ame")
        self.key(engine_mod.VK_SPACE)
        self.wait()
        self.key(engine_mod.VK_LEFT, engine_mod.SHIFT)  # 「あ」「め」に区切り直す
        self.wait()
        self.key(engine_mod.VK_RETURN)
        self.e.handle("100:1", "FOCUS")
        r = self.records()[0]
        self.assertEqual([c["out"] for c in r["convs"]], [["あめ"], ["あ", "め"]])
        self.assertFalse(r["convs"][1]["auto"])
        self.assertEqual(r["commit"], "亜目")
        self.assertEqual(r["after"]["end"], "focus")

    def test_kana_and_abandon(self):
        self.type("ame")
        self.key(engine_mod.VK_F7)
        self.type("kyou")
        self.key(engine_mod.VK_ESCAPE)
        recs = self.records()
        self.assertEqual([r["kind"] for r in recs], ["katakana", "abandon"])
        self.assertEqual(recs[0]["commit"], "アメ")
        self.assertEqual(recs[0]["reading"], "あめ")
        self.assertEqual(recs[1]["reading"], "きょう")
        self.assertEqual(recs[1]["reason"], "esc")

    def test_chained_commit(self):
        self.type("ame")
        self.key(engine_mod.VK_SPACE)
        self.wait()
        self.type("a")  # 変換中に次を打つと確定して続く
        self.key(engine_mod.VK_RETURN)
        self.e.shutdown()
        recs = self.records()
        self.assertEqual([r["commit"] for r in recs], ["雨", "あ"])
        self.assertEqual(recs[0]["after"]["end"], "chain")
        self.assertEqual(recs[1]["keys"], ["a", "ENT"])

    def test_disabled(self):
        self.log.enabled = lambda: False
        self.type("ame")
        self.key(engine_mod.VK_RETURN)
        self.e.shutdown()
        self.assertEqual(self.records(), [])

    def test_key_name(self):
        self.assertEqual(key_name(0x5A, 2), "C-z")
        self.assertEqual(key_name(0x25, 1), "S-L")
        self.assertEqual(key_name(0x41, 0, "a"), "a")


if __name__ == "__main__":
    unittest.main()

import json
import os
import socket
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"))

from exner import posix_ipc  # noqa: E402
from exner.userwords import UserWords  # noqa: E402


def _req_ephemeral(sock_path, client_id, line):
    """ソケットを 1 リクエストごとに開閉する通信でも入力中の文字が消えないことを確認する。"""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(sock_path)
        s.sendall(f"CLIENT\t{client_id}\n{line}\n".encode("utf-8"))
        buf = b""
        while buf.count(b"\n") < 2:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    lines = buf.decode("utf-8").split("\n")
    return lines[1] if len(lines) >= 2 else ""


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "Unix ドメインソケットのない環境（Windows の Python）では動かさない")
class PosixIPCTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock_path = os.path.join(self.tmp.name, "exner-test.sock")
        self.daemon = posix_ipc.HeadlessDaemon(socket_path=self.sock_path)
        self.daemon.engine.user_words = UserWords(os.path.join(self.tmp.name, "user_words.json"))
        # 本人の設定ファイルを読み書きしない(切り替えのテストが本物の設定を変えてしまう)
        from exner.config import DEFAULTS
        self.daemon.settings.path = os.path.join(self.tmp.name, "settings.json")
        self.daemon.settings.data = dict(DEFAULTS)
        self.daemon.settings["ai_enabled"] = False
        self.daemon.settings["live_conversion"] = False
        self.daemon.server.start()

    def test_new_word_is_told_once_while_fresh(self):
        ask = lambda: json.loads(_req_ephemeral(self.sock_path, "mac:1", "NEW_WORD"))  # noqa: E731
        self.daemon.engine.user_words.path = os.path.join(self.tmp.name, "user_words.json")
        self.daemon.engine.user_words.data = {}
        self.assertIsNone(ask())
        self.daemon.engine.on_assembled("しよう", "視葉")
        self.assertEqual(ask(), {"reading": "しよう", "word": "視葉"})
        self.assertIsNone(ask())
        self.daemon.engine.on_assembled("しよう", "視葉")  # 2 回目は回数を足すだけで知らせない
        self.assertIsNone(ask())
        self.daemon.engine.on_assembled("たいし", "胎脂")
        t, r, w = self.daemon.new_word
        self.daemon.new_word = (t - posix_ipc.HeadlessDaemon.WORD_FRESH - 1, r, w)
        self.assertIsNone(ask())

    def tearDown(self):
        if self.daemon.server.sock:
            self.daemon.server.sock.close()
        self.tmp.cleanup()

    def test_ephemeral_and_persistent_requests_keep_composition(self):
        cid = "mac:test1"
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "PING"), "PONG")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "MODE"), "1")

        # 1 キーごとにソケットを開閉しても「k」+「a」→「か」が維持されること
        # (打ちかけのローマ字は入力中から全角で出る: k → ｋ)
        r1 = _req_ephemeral(self.sock_path, cid, "KEY\t75\t0\t\tk")
        self.assertEqual(r1, "1\t\tｋ")
        r2 = _req_ephemeral(self.sock_path, cid, "KEY\t65\t0\t\ta")
        self.assertEqual(r2, "1\t\tか")

        # 大文字 A は英語の語として半角のまま入力に入ること(変換で全角も選べる)
        r3 = _req_ephemeral(self.sock_path, cid, "KEY\t65\t1\t\tA")
        self.assertEqual(r3, "1\t\tかA")

        # 永続接続での Space 変換 → VIEW JSON → Enter 確定
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(self.sock_path)

            def ask(line):
                s.sendall(f"CLIENT\t{cid}\n{line}\n".encode("utf-8"))
                buf = b""
                while buf.count(b"\n") < 2:
                    buf += s.recv(4096)
                return buf.decode("utf-8").split("\n")[1]

            ask("KEY\t32\t0\t\t")  # Space
            deadline = time.monotonic() + 2.0
            while ask("PENDING") == "1" and time.monotonic() < deadline:
                time.sleep(0.01)
            view = json.loads(ask("VIEW"))
            self.assertIsNotNone(view)
            self.assertTrue(len(view["cands"]) >= 1)

            fin = ask("KEY\t13\t0\t\t")  # Enter
            parts = fin.split("\t")
            self.assertEqual(parts[0], "1")
            self.assertTrue(len(parts[1]) >= 2)
            self.assertEqual(parts[2], "")

    def test_info_and_toggles(self):
        cid = "mac:test2"
        info = json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))
        self.assertFalse(info["ai_enabled"])
        self.assertFalse(info["live_conversion"])

        self.assertEqual(_req_ephemeral(self.sock_path, cid, "TOGGLE_AI"), "1")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "TOGGLE_LIVE"), "1")
        info2 = json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))
        self.assertTrue(info2["ai_enabled"])
        self.assertTrue(info2["live_conversion"])

    def test_kana_input_toggle_and_key_position(self):
        """かな入力: macOS の入力メニューの切り替えと、キーの場所(6 つ目の欄)でかなになること。"""
        cid = "mac:kana"
        self.assertFalse(json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))["kana_input"])
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "TOGGLE_KANA"), "1")
        self.assertTrue(json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))["kana_input"])
        r = _req_ephemeral(self.sock_path, cid, "KEY\t84\t0\t\tt\t84")  # t の場所 → か
        self.assertEqual(r.split("\t")[2], "か")
        r = _req_ephemeral(self.sock_path, cid, "KEY\t186\t0\t\t[\t192")  # @ の場所 → 濁点
        self.assertEqual(r.split("\t")[2], "が")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "SET_KANA\t0"), "OK")
        self.assertFalse(self.daemon.settings["kana_input"])

    def test_space_width_and_symbol_word(self):
        cid = "mac:space"
        self.assertEqual(json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))["space_mode"], "auto")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "SET_SPACE\twide"), "NG")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "SET_SPACE\tfull"), "OK")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "KEY\t32\t0\t\t"), "1\t\u3000\t")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "SET_SPACE\thalf"), "OK")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "KEY\t32\t0\t\t"), "0\t\t")
        self.assertTrue(json.loads(_req_ephemeral(self.sock_path, cid, "WORDS_ADD\t()\t（）"))["ok"])
        self.assertEqual(self.daemon.engine.user_words.lookup("（）"), [("（）", 2)])  # 打って入る形で登録する
        self.assertFalse(json.loads(_req_ephemeral(self.sock_path, cid, "WORDS_ADD\tabc\tABC"))["ok"])

    def test_candidate_size(self):
        """mac・Linux の入力メニューの「候補ウィンドウの大きさ」。VIEW の zoom に倍率が乗る。"""
        cid = "mac:size"
        self.assertEqual(json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))["candidate_size"], "medium")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "SET_CAND_SIZE\tlarge"), "OK")
        self.assertEqual(_req_ephemeral(self.sock_path, cid, "SET_CAND_SIZE\thuge"), "NG")  # 知らない大きさは受けない
        self.assertEqual(json.loads(_req_ephemeral(self.sock_path, cid, "INFO"))["candidate_size"], "large")
        self.assertEqual(json.loads(_req_ephemeral(self.sock_path, cid, "VIEW")), None)  # 候補が無ければ null のまま
        for ch in "kyou":
            _req_ephemeral(self.sock_path, cid, f"KEY\t{ord(ch.upper())}\t0\t\t{ch}")
        _req_ephemeral(self.sock_path, cid, "KEY\t32\t0\t\t")  # Space
        deadline = time.monotonic() + 2.0
        while _req_ephemeral(self.sock_path, cid, "PENDING") == "1" and time.monotonic() < deadline:
            time.sleep(0.01)
        view = json.loads(_req_ephemeral(self.sock_path, cid, "VIEW"))
        self.assertTrue(view["cands"])
        self.assertAlmostEqual(view["zoom"], 1.2)

    def test_user_dictionary_commands(self):
        """ユーザー辞書の窓(macOS の入力メニュー・Linux の dict_window)が使う WORDS_* 命令。"""
        from exner.userwords import UserWords
        self.daemon.engine.user_words = UserWords(os.path.join(self.tmp.name, "user_words.json"))
        cid = "dict-window"

        def ask(*parts):
            return json.loads(_req_ephemeral(self.sock_path, cid, "\t".join(parts)))

        self.assertEqual(ask("WORDS"), {"auto": True, "items": []})
        self.assertFalse(ask("WORDS_ADD", "abc", "語")["ok"])          # 読みはひらがなだけ
        self.assertFalse(ask("WORDS_ADD", "", "語")["ok"])
        self.assertTrue(ask("WORDS_ADD", "サイコウ", "再校")["ok"])     # カタカナの読みはひらがなにする
        self.assertTrue(ask("WORDS_ADD", "しよう", "視葉", "固有名詞")["ok"])
        items = ask("WORDS")["items"]
        self.assertEqual({(r, w, how, pos) for r, w, _, how, pos in items},
                         {("さいこう", "再校", "manual", "名詞"), ("しよう", "視葉", "manual", "固有名詞")})
        self.assertEqual(self.daemon.engine.user_words.lookup("さいこう")[0][0], "再校")

        self.assertEqual(ask("WORDS_DEL", "さいこう", "再校", "しよう", "視葉")["removed"], 2)
        self.assertEqual(ask("WORDS")["items"], [])

        self.assertEqual(ask("WORDS_AUTO", "0"), {"ok": True, "auto": False})
        self.assertFalse(self.daemon.settings["user_words_auto"])
        self.assertFalse(ask("WORDS")["auto"])

        src = os.path.join(self.tmp.name, "in.txt")
        with open(src, "w", encoding="utf-8") as f:
            f.write("たいし\t胎脂\t名詞\nしよう\t視葉\t名詞\n")
        res = ask("WORDS_IMPORT", src)
        self.assertTrue(res["ok"])
        self.assertIn("2 語を読み込みました", res["message"])
        out = os.path.join(self.tmp.name, "out.txt")
        self.assertEqual(ask("WORDS_EXPORT", out), {"ok": True, "message": "2 語を書き出しました。"})
        self.assertFalse(ask("WORDS_IMPORT", os.path.join(self.tmp.name, "none.txt"))["ok"])


if __name__ == "__main__":
    unittest.main()

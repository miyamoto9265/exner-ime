import json
import os
import socket
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"))

from exner import posix_ipc  # noqa: E402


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
        # 本人の設定ファイルを読み書きしない(切り替えのテストが本物の設定を変えてしまう)
        from exner.config import DEFAULTS
        self.daemon.settings.path = os.path.join(self.tmp.name, "settings.json")
        self.daemon.settings.data = dict(DEFAULTS)
        self.daemon.settings["ai_enabled"] = False
        self.daemon.settings["live_conversion"] = False
        self.daemon.server.start()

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


if __name__ == "__main__":
    unittest.main()

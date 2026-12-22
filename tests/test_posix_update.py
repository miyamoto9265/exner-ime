"""macOS / Linux の常駐プロセスの更新の流れ(通信はしない。updater の関数を差し替える)。"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import posix_update  # noqa: E402
from exner.config import Settings  # noqa: E402

INFO = {"version": "9.9.9", "url": "https://exner.jp/download/9.9.9/x.dmg", "size": 10, "sha256": "ab" * 32,
        "name": "x.dmg"}


class Fake:
    def __init__(self, info=INFO, fail=False, path="/tmp/x.dmg"):
        self.info, self.fail, self.path = info, fail, path
        self.checked, self.opened, self.notes = [], [], []

    def check(self, key):
        self.checked.append(key)
        if self.fail:
            raise OSError("offline")
        return self.info

    def download(self, info, progress):
        progress(5, 10)
        return self.path


class PosixUpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(os.path.join(self.tmp.name, "settings.json"))  # 本人の設定は読み書きしない

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, fake):
        return posix_update.Updater(self.settings, check=fake.check, download=fake.download,
                                    opener=fake.opened.append, notifier=lambda t, b: fake.notes.append(t))

    def test_found_then_install_opens_the_file(self):
        f = Fake()
        u = self.make(f)
        u.check(wait=True)
        self.assertEqual(f.checked, [posix_update.KEY])
        self.assertEqual(u.status()["version"], "9.9.9")
        self.assertEqual(len(f.notes), 1)
        u.install(wait=True)
        self.assertEqual(f.opened, ["/tmp/x.dmg"])
        self.assertEqual(u.status()["state"], "インストーラーを開きました")

    def test_no_download_without_new_version_or_bad_checksum(self):
        f = Fake(info=None)
        u = self.make(f)
        u.check(wait=True)
        self.assertEqual(u.status()["state"], "最新のバージョンです")
        u.install(wait=True)
        self.assertEqual(f.opened, [])
        f2 = Fake(path=None)  # SHA-256 が合わないと download は None を返す
        u2 = self.make(f2)
        u2.check(wait=True)
        u2.install(wait=True)
        self.assertEqual(f2.opened, [])
        self.assertTrue(u2.status()["state"].startswith("ダウンロードできませんでした"))

    def test_offline_is_quiet_unless_asked(self):
        f = Fake(fail=True)
        u = self.make(f)
        u.check(manual=False, wait=True)
        self.assertEqual((u.status()["state"], f.notes), ("", []))
        u.check(manual=True, wait=True)
        self.assertTrue(u.status()["state"].startswith("確かめられませんでした"))

    def test_auto_check_follows_setting_and_interval(self):
        f = Fake(info=None)
        u = self.make(f)
        self.settings["update_check"] = False
        u.tick()
        time.sleep(0.05)
        self.assertEqual(f.checked, [])
        u.handle("UPDATE_AUTO\t1")
        self.assertTrue(self.settings["update_check"])
        u.tick()
        time.sleep(0.05)
        u.tick()  # 続けては確かめない
        time.sleep(0.05)
        self.assertEqual(len(f.checked), 1)
        self.assertFalse(json.loads(u.handle("UPDATE_AUTO\t0"))["auto"])


if __name__ == "__main__":
    unittest.main()

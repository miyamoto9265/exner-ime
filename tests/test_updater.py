"""新しい版の見分け方(通信はしない)。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import updater  # noqa: E402


def release(tag, name="exner-ime-1.0.1-setup.exe", digest="sha256:" + "ab" * 32, **kw):
    return {"tag_name": tag, "assets": [{"name": name, "browser_download_url": "https://example.invalid/" + name,
                                         "size": 10, "digest": digest}], **kw}


class UpdaterTest(unittest.TestCase):
    def test_newer_version_is_found(self):
        info = updater.newer(release("v1.0.1"), current="1.0.0")
        self.assertEqual(info["version"], "1.0.1")
        self.assertEqual(info["sha256"], "ab" * 32)

    def test_same_or_older_is_ignored(self):
        self.assertIsNone(updater.newer(release("v1.0.0"), current="1.0.0"))
        self.assertIsNone(updater.newer(release("v0.9.9"), current="1.0.0"))
        self.assertIsNone(updater.newer(release("v1.0.10"), current="1.0.10"))
        self.assertIsNotNone(updater.newer(release("v1.0.10"), current="1.0.9"))  # 数字で比べる

    def test_drafts_prereleases_and_missing_installer_are_ignored(self):
        self.assertIsNone(updater.newer(release("v2.0.0", prerelease=True), current="1.0.0"))
        self.assertIsNone(updater.newer(release("v2.0.0", draft=True), current="1.0.0"))
        self.assertIsNone(updater.newer(release("v2.0.0", name="exner-lm-v2.zip"), current="1.0.0"))
        self.assertIsNone(updater.newer({"tag_name": "nightly"}, current="1.0.0"))

    def test_download_refuses_without_checksum(self):
        info = updater.newer(release("v1.0.1", digest=None), current="1.0.0")
        self.assertIsNone(info["sha256"])
        self.assertIsNone(updater.download(info))


if __name__ == "__main__":
    unittest.main()

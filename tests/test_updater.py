"""新しい版の見分け方(通信はしない)。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import updater  # noqa: E402


def manifest(version, key="windows-x64", name=None, sha="ab" * 32, url=None, **kw):
    name = name or f"exner-ime-{version}-setup.exe"
    url = url or f"https://exner.jp/download/{version}/{name}"
    return {"schema": 1, "version": version, "date": "2026-12-20",
            "files": {key: {"url": url, "size": 10, "sha256": sha}}, **kw}


class UpdaterTest(unittest.TestCase):
    def test_newer_version_is_found(self):
        info = updater.newer(manifest("1.0.1"), current="1.0.0")
        self.assertEqual(info["version"], "1.0.1")
        self.assertEqual(info["sha256"], "ab" * 32)
        self.assertEqual(info["name"], "exner-ime-1.0.1-setup.exe")
        self.assertEqual(info["url"], "https://exner.jp/download/1.0.1/exner-ime-1.0.1-setup.exe")

    def test_same_or_older_is_ignored(self):
        self.assertIsNone(updater.newer(manifest("1.0.0"), current="1.0.0"))
        self.assertIsNone(updater.newer(manifest("0.9.9"), current="1.0.0"))
        self.assertIsNone(updater.newer(manifest("1.0.10"), current="1.0.10"))
        self.assertIsNotNone(updater.newer(manifest("1.0.10"), current="1.0.9"))  # 数字で比べる

    def test_each_os_reads_its_own_file(self):
        m = manifest("1.0.1", key="macos-arm64", name="exner-ime-1.0.1-macos-arm64.pkg")
        self.assertIsNone(updater.newer(m, current="1.0.0"))  # Windows 用が載っていない
        info = updater.newer(m, current="1.0.0", key="macos-arm64")
        self.assertEqual(info["name"], "exner-ime-1.0.1-macos-arm64.pkg")

    def test_broken_or_foreign_manifest_is_ignored(self):
        self.assertIsNone(updater.newer(manifest("2.0.0", schema=2), current="1.0.0"))
        self.assertIsNone(updater.newer({"version": "nightly", "schema": 1}, current="1.0.0"))
        self.assertIsNone(updater.newer([], current="1.0.0"))
        self.assertIsNone(updater.newer(manifest("2.0.0", url="https://example.invalid/x.exe"), current="1.0.0"))
        self.assertIsNone(updater.newer(manifest("2.0.0", url="http://exner.jp/download/2.0.0/x.exe"),
                                        current="1.0.0"))
        self.assertIsNone(updater.newer(manifest("2.0.0", url="https://exner.jp/download/2.0.0/..%5Cx.exe"),
                                        current="1.0.0"))

    def test_download_refuses_without_checksum(self):
        for sha in (None, "", "xyz", "ab" * 31):
            info = updater.newer(manifest("1.0.1", sha=sha), current="1.0.0")
            self.assertIsNone(info["sha256"])
            self.assertIsNone(updater.download(info))


if __name__ == "__main__":
    unittest.main()

"""新しい版の見分け方(通信はしない)。"""
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from exner import updater  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import publish_download  # noqa: E402
import reuse_manifest  # noqa: E402

REQ = "cd" * 32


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
        m = manifest("1.0.1", key="macos-arm64", name="exner-ime-1.0.1-macos-arm64.dmg")
        self.assertIsNone(updater.newer(m, current="1.0.0"))  # Windows 用が載っていない
        info = updater.newer(m, current="1.0.0", key="macos-arm64")
        self.assertEqual(info["name"], "exner-ime-1.0.1-macos-arm64.dmg")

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


def with_patch(version, **patch):
    m = manifest(version)
    p = {"url": f"https://exner.jp/download/{version}/exner-ime-{version}-update.exe", "size": 5,
         "sha256": "ef" * 32, "requires": REQ}
    p.update(patch)
    m["files"]["windows-x64"]["update"] = p
    return m


class SmallUpdateTest(unittest.TestCase):
    def test_patch_is_read(self):
        info = updater.newer(with_patch("1.2.1"), current="1.2.0")
        self.assertEqual(info["patch"]["name"], "exner-ime-1.2.1-update.exe")
        self.assertEqual(info["patch"]["requires"], REQ)
        self.assertEqual(info["name"], "exner-ime-1.2.1-setup.exe")  # 全部入りもそのまま

    def test_bad_patch_is_dropped_but_full_stays(self):
        for bad in ({"url": "https://example.invalid/x.exe"}, {"sha256": "zz"}, {"requires": ""},
                    {"url": "https://exner.jp/download/1.2.1/..%5Cx.exe"}):
            info = updater.newer(with_patch("1.2.1", **bad), current="1.2.0")
            self.assertNotIn("patch", info)
            self.assertEqual(info["name"], "exner-ime-1.2.1-setup.exe")

    def test_download_prefers_patch_and_falls_back(self):
        info = updater.newer(with_patch("1.2.1"), current="1.2.0")
        got = []
        orig = updater._fetch
        try:
            updater._fetch = lambda i, progress: got.append(i["name"]) or (None if "update" in i["name"] else "full")
            self.assertEqual(updater.download(info, reuse=lambda req: True), "full")
            self.assertEqual(got, ["exner-ime-1.2.1-update.exe", "exner-ime-1.2.1-setup.exe"])
            got.clear()
            self.assertEqual(updater.download(info, reuse=lambda req: False), "full")
            self.assertEqual(got, ["exner-ime-1.2.1-setup.exe"])  # 手元のモデルが合わなければ全部入りだけ
            got.clear()
            updater._fetch = lambda i, progress: got.append(i["name"]) or i["name"]
            self.assertEqual(updater.download(info, reuse=lambda req: req == REQ), "exner-ime-1.2.1-update.exe")
        finally:
            updater._fetch = orig

    def test_can_reuse_checks_id_and_files(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "models", "lm"))
            for sub in ("models/exner-lm", "mozcpy/dic"):
                os.makedirs(os.path.join(d, *sub.split("/")))
            with open(os.path.join(d, "models", "lm", "model.onnx"), "wb") as f:
                f.write(b"weights")
            with open(os.path.join(d, "mozcpy", "dic", "sys.dic"), "wb") as f:
                f.write(b"dic")
            m = reuse_manifest.build(d)
            self.assertEqual(m["files"]["models/lm/model.onnx"], hashlib.sha256(b"weights").hexdigest())
            path = os.path.join(d, "reuse.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(m, f)
            self.assertTrue(updater.can_reuse(m["id"], path))
            self.assertFalse(updater.can_reuse("00" * 32, path))  # 新しい版のモデルが違う
            with open(os.path.join(d, "mozcpy", "dic", "sys.dic"), "wb") as f:
                f.write(b"broken")
            self.assertFalse(updater.can_reuse(m["id"], path))  # 手元のファイルが壊れている
            self.assertFalse(updater.can_reuse(m["id"], os.path.join(d, "none.json")))  # 1.1.0 までは reuse.json が無い
            self.assertNotEqual(reuse_manifest.build(d)["id"], m["id"])
            self.assertIn("ReuseFileOk(Dir + '\\models\\lm\\model.onnx'", reuse_manifest.iss_code(m))
            self.assertIn('{code:OldInternal}\\mozcpy\\dic\\sys.dic', reuse_manifest.iss_files(m))


class PublishMergeTest(unittest.TestCase):
    full = {"url": "u", "size": 1, "sha256": "ab" * 32}
    upd = {"url": "v", "size": 1, "sha256": "ef" * 32, "requires": REQ}

    def test_update_rides_on_full(self):
        m = publish_download.merge({}, "1.2.0", {"windows-x64": self.full}, {"windows-x64": self.upd}, "d")
        self.assertEqual(m["files"]["windows-x64"]["update"]["requires"], REQ)
        self.assertEqual(m["files"]["windows-x64"]["url"], "u")

    def test_other_os_kept_and_reupload_drops_update(self):
        old = publish_download.merge({}, "1.2.0", {"windows-x64": self.full, "linux-amd64": self.full},
                                     {"windows-x64": self.upd}, "d")
        m = publish_download.merge(old, "1.2.0", {"windows-x64": dict(self.full, url="u2")}, {}, "d")
        self.assertNotIn("update", m["files"]["windows-x64"])
        self.assertIn("linux-amd64", m["files"])
        m = publish_download.merge(m, "1.2.0", {}, {"windows-x64": self.upd}, "d")  # 後から update だけ
        self.assertEqual(m["files"]["windows-x64"]["update"]["url"], "v")
        self.assertNotIn("update", old["files"]["linux-amd64"])

    def test_update_needs_full(self):
        with self.assertRaises(SystemExit):
            publish_download.merge({}, "1.2.0", {}, {"windows-x64": self.upd}, "d")
        old = publish_download.merge({}, "1.1.0", {"windows-x64": self.full}, {}, "d")
        with self.assertRaises(SystemExit):  # 版が違う全部入りには付けない
            publish_download.merge(old, "1.2.0", {}, {"windows-x64": self.upd}, "d")

    def test_file_names(self):
        self.assertEqual(publish_download.kind_of("exner-ime-1.2.0-update.exe")[1:], (
            "windows-x64", "application/vnd.microsoft.portable-executable", True))
        self.assertFalse(publish_download.kind_of("exner-ime-1.2.0-setup.exe")[3])


if __name__ == "__main__":
    unittest.main()

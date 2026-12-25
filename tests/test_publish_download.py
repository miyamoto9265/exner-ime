"""tools/publish_download.py の、版の一覧(versions.json)の作り方。"""
import importlib.util
import pathlib
import unittest
from types import SimpleNamespace
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "publish_download", pathlib.Path(__file__).resolve().parent.parent / "tools" / "publish_download.py")
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)


def manifest(version, date="2026-12-26", keys=("windows-x64",)):
    return {"schema": 1, "version": version, "date": date,
            "files": {k: {"url": f"https://exner.jp/download/{version}/{k}", "size": 1, "sha256": "0" * 64,
                          "update": {"size": 2}} for k in keys}}


class VersionsTest(unittest.TestCase):
    def test_adds_newest_first_by_number(self):
        v = {}
        for x in ("1.9.0", "1.10.0", "1.2.0"):
            v = pub.merge_versions(v, manifest(x))
        self.assertEqual([r["version"] for r in v["versions"]], ["1.10.0", "1.9.0", "1.2.0"])
        self.assertEqual(set(v["versions"][0]["files"]["windows-x64"]), {"url", "size"})

    def test_same_version_is_replaced_and_keeps_date(self):
        v = pub.merge_versions({}, manifest("1.4.0", "2026-12-26"))
        v = pub.merge_versions(v, manifest("1.4.0", "2026-12-27", ("windows-x64", "macos-arm64")))
        self.assertEqual(len(v["versions"]), 1)
        self.assertEqual(v["versions"][0]["date"], "2026-12-26")
        self.assertEqual(len(v["versions"][0]["files"]), 2)

    def test_read_failure_is_not_treated_as_empty(self):
        for err, ok in (("(404) when calling HeadObject", True), ("Could not connect to the endpoint", False)):
            with mock.patch.object(pub, "aws", return_value=SimpleNamespace(returncode=1, stdout="", stderr=err)):
                if ok:
                    self.assertEqual(pub.read_json("b", "k"), {})
                else:
                    self.assertRaises(SystemExit, pub.read_json, "b", "k")


if __name__ == "__main__":
    unittest.main()

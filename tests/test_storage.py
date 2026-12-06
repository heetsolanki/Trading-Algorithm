import contextlib
import io
import json
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from trading.__main__ import main


class StorageReportTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.roots = [self.base / name for name in ("history", "contracts", "expired-options", "listings")]
        for root in self.roots:
            root.mkdir()
        self.args = []
        for flag, root in zip(("--archive", "--master-archive", "--option-archive", "--listing-archive"), self.roots):
            self.args.extend((flag, str(root)))

    def report(self, expected_code):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([*self.args, "storage-report"]), expected_code)
        return json.loads(out.getvalue())

    def test_exact_sizes_across_roots_and_per_volume_free_space(self):
        for i, root in enumerate(self.roots, 1):
            (root / "sample").write_bytes(b"x" * i)
        (self.base / "excluded").write_bytes(b"x" * 20)
        with patch("trading.storage.shutil.disk_usage",
                   side_effect=[SimpleNamespace(total=1000, free=i) for i in (100, 200, 300, 0)]):
            report = self.report(0)
        self.assertTrue(report["complete"])
        self.assertFalse(report["entries_enabled"])
        self.assertEqual((report["measured_file_bytes"], report["measured_files"]), (10, 4))
        self.assertEqual([r["volume"]["free_bytes"] for r in report["archives"].values()], [100, 200, 300, 0])

    def test_incomplete_publication_and_missing_required_files(self):
        history, master, options, listings = self.roots
        pending = options / ".pending-example" / "capture"
        pending.mkdir(parents=True)
        (pending / "response.bin").write_bytes(b"1234567")
        (options / ".capturing-NIFTY").mkdir()
        key = "a" * 64
        for parent in (history, master, listings):
            (parent / key).mkdir()
        for name, data in (("manifest.json", b'{"rows":375}'), ("request.json", b"{}"), ("response.bin", b"data")):
            (history / key / name).write_bytes(data)
        report = self.report(1)
        groups = report["archives"]
        self.assertEqual(groups["expired_options"]["pending_bytes"], 7)
        self.assertEqual(len(groups["expired_options"]["incomplete_captures"]), 2)
        self.assertEqual(groups["index_history"]["incomplete_captures"][0]["files"], ["candles.parquet"])
        self.assertIn("NSE_FO.csv", groups["contracts"]["incomplete_captures"][0]["files"])
        self.assertIn("NIFTY-expiry_dates.json", groups["listings"]["incomplete_captures"][0]["files"])
        (history / key / "manifest.json").write_bytes(b'{"rows":0}')
        self.assertFalse(self.report(1)["archives"]["index_history"]["incomplete_captures"])

    def test_partial_measurement_survives_missing_denied_and_linked_paths(self):
        history, master, options, listings = self.roots
        master.rmdir()
        denied = history / "private"
        denied.mkdir()
        (denied / "unknown").write_bytes(b"private")
        (history / "accessible").write_bytes(b"123")
        link = options / "linked"
        link.mkdir()
        (link / "excluded").write_bytes(b"12345")
        iterdir, lstat = Path.iterdir, Path.lstat

        def guarded_iterdir(path):
            if path == denied:
                raise PermissionError
            return iterdir(path)

        def guarded_lstat(path):
            if path == link:
                return SimpleNamespace(st_mode=stat.S_IFLNK)
            return lstat(path)

        with patch.object(Path, "iterdir", guarded_iterdir), patch.object(Path, "lstat", guarded_lstat):
            report = self.report(1)
        self.assertFalse(report["complete"])
        self.assertEqual(report["measured_file_bytes"], 3)
        groups = report["archives"]
        self.assertEqual(groups["index_history"]["scan_issues"], [dict(path="private", reason="access denied")])
        self.assertIsNone(groups["contracts"]["volume"])
        self.assertEqual(groups["contracts"]["scan_issues"][0]["reason"], "path missing")
        self.assertEqual(groups["expired_options"]["scan_issues"][0]["reason"], "link or volume boundary skipped")

    def test_capacity_query_failure_and_overlapping_roots(self):
        with patch("trading.storage.shutil.disk_usage", side_effect=OSError):
            report = self.report(1)
        self.assertTrue(all(r["volume"] is None for r in report["archives"].values()))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main([*self.args, "--archive", str(self.roots[1] / "child"), "storage-report"]), 2)
        self.assertIn("non-overlapping", err.getvalue())

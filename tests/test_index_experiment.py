import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trading.archive import json_digest, scan_index_captures
from trading.index_experiment import experiment_plan


class ExperimentTests(unittest.TestCase):
    def test_folds_use_only_strictly_earlier_registered_dates(self):
        plan = experiment_plan()
        days = sorted(plan["specification"]["sessions"])
        self.assertEqual(len(days), 7)
        self.assertEqual([f["evaluation"] for f in plan["folds"]], days[1:])
        for fold in plan["folds"]:
            self.assertEqual(fold["training"], [d for d in days if d < fold["evaluation"]])

    def test_specification_edits_fail_closed(self):
        spec = experiment_plan()["specification"]
        spec["sessions"]["2099-01-01"] = "0" * 64
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "changed.json"
            path.write_text(json.dumps(spec), encoding="utf-8")
            with patch("trading.index_experiment.SPEC_PATH", path), self.assertRaisesRegex(ValueError, "digest"):
                experiment_plan()

    def test_mixed_archive_is_rejected_before_any_capture_is_read(self):
        with tempfile.TemporaryDirectory() as tmp, patch("trading.archive._read_capture") as read:
            root = Path(tmp)
            (root / "development").mkdir()
            (root / "holdout").mkdir()
            with self.assertRaisesRegex(ValueError, "development snapshot"):
                scan_index_captures(root, {}, inventory_sha256=json_digest(["development"]))
            read.assert_not_called()

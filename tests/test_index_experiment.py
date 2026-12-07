import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trading.archive import json_digest, scan_index_captures
from trading.index_experiment import _fit, experiment_plan, run_experiment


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

    def test_substituted_replay_does_not_reach_features_or_fitting(self):
        plan = experiment_plan()
        with patch("trading.index_experiment.replay_catalog_sessions") as replay, \
                patch("trading.index_experiment.index_research_rows") as features:
            replay.return_value = dict(sessions=[dict(session="2099-01-01", replay_id="0" * 64)])
            with self.assertRaisesRegex(ValueError, "registered development sessions"):
                run_experiment(Path("unused"))
            self.assertEqual(replay.call_args.args[1], list(plan["specification"]["sessions"].values()))
            self.assertEqual(replay.call_args.kwargs["inventory_sha256"], plan["specification"]["archive_inventory_sha256"])
            features.assert_not_called()

    def test_unseen_sign_uses_previous_unconditional_mean(self):
        training = [dict(features=dict(simple_return="0.01"), realized_return="0.02"),
                    dict(features=dict(simple_return="0"), realized_return="0.04")]
        groups = _fit(training, ("negative", "zero", "positive"), "0.030000000000")
        self.assertEqual(groups["negative"], dict(training_rows=0, forecast="0.030000000000"))
        self.assertEqual(groups["zero"], dict(training_rows=1, forecast="0.040000000000"))

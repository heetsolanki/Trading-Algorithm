import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from trading.__main__ import main
from trading.archive import json_digest
from trading.index_comparison import compare_family_fixture, comparison_protocol
from trading.index_sensitivity import FIXTURE_PATH, score_sensitivity_fixture


class FamilyComparisonTests(unittest.TestCase):
    def test_every_session_and_family_mean_matches_the_retained_comparisons(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["index-sensitivity-fixture", "--compare-sessions"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report.pop("report_sha256"), json_digest(report))
        self.assertEqual(report["evaluation_sessions"], ["2000-01-04", "2000-01-05"])
        self.assertEqual(report["evaluation_session_count"], 2)
        self.assertIsNone(report["independent_session_count"])
        self.assertEqual(report["inference"], "INSUFFICIENT INDEPENDENT EVIDENCE")
        self.assertEqual((report["evidence"], report["decision"], report["entries_enabled"]), ("SOFTWARE FIXTURE", "NO TRADE", False))
        with FIXTURE_PATH.with_name("index_sensitivity_scores_v1.csv").open(newline="", encoding="utf-8") as f:
            retained = list(csv.DictReader(f))
        self.assertEqual([v["minimum_group_rows"] for v in report["variants"]], [1, 3, 5])
        for variant in report["variants"]:
            self.assertEqual([c["sampling"] for c in variant["comparisons"]], ["all_rows", "non_overlapping"])
            for comparison in variant["comparisons"]:
                rows = [r for r in retained if int(r["minimum_group_rows"]) == variant["minimum_group_rows"]
                        and r["sampling"] == comparison["sampling"]]
                self.assertEqual([s["session"] for s in comparison["sessions"]], report["evaluation_sessions"])
                for ref in ("zero_mae", "prior_mean_mae"):
                    daily = []
                    for session in comparison["sessions"]:
                        pair = [r for r in rows if r["session"] == session["session"]]
                        self.assertEqual(len(pair), 2)
                        self.assertEqual(session["scored_rows_by_index"], {r["symbol"]: int(r["scored_rows"]) for r in pair})
                        difference = sum(Fraction(r["feature_mae"]) - Fraction(r[ref]) for r in pair) / 2
                        self.assertEqual(Fraction(session["mae_differences"][ref]), round(difference, 12))
                        daily.append(difference)
                    self.assertEqual(Fraction(comparison["mean_mae_differences"][ref]), round(sum(daily)/2, 12))

    def test_plan_only_and_protocol_change_do_not_read_observations(self):
        with patch("trading.index_sensitivity.FIXTURE_PATH", Path("absent")), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["index-sensitivity-fixture", "--comparison-plan"]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp) / "changed.json"
            changed.write_text(json.dumps(dict(json.loads(out.getvalue()), sampling=["all_rows"])), encoding="utf-8")
            with patch("trading.index_comparison.PROTOCOL_PATH", changed), \
                    patch("trading.index_comparison.score_sensitivity_fixture") as score, self.assertRaisesRegex(ValueError, "declaration"):
                compare_family_fixture()
            score.assert_not_called()

    def test_incomplete_or_resigned_family_report_cannot_be_compared(self):
        report = score_sensitivity_fixture()
        self.assertEqual(report.pop("report_sha256"), comparison_protocol()["family_report_sha256"])
        report["variants"].pop()
        for digest in (comparison_protocol()["family_report_sha256"], json_digest(report)):
            with patch("trading.index_comparison.score_sensitivity_fixture", return_value=dict(report, report_sha256=digest)), \
                    self.assertRaisesRegex(ValueError, "bound"):
                compare_family_fixture()


"""Tests for development-only strategy qualification."""

import unittest
import contextlib
import io
import json
from copy import deepcopy
from unittest.mock import patch

from trading.archive import json_digest
from trading.__main__ import main
from trading.qualification import assess_qualification


class QualificationTests(unittest.TestCase):

    def setUp(self):
        score = dict(
            scored_rows=300,
            feature_mae="0.002",
            prior_mean_mae="0.003",
            zero_mae="0.004",
        )

        folds = [
            dict(
                evaluation="2026-03-09",
                symbols={
                    "NSE:NIFTY50-INDEX": {
                        "all_rows": dict(score),
                        "non_overlapping": dict(
                            score, scored_rows=5
                        ),
                    }
                },
            )
        ]

        self.report = dict(
            experiment="test_candidate",
            folds=folds,
            folds_sha256=json_digest(folds),
            evidence="DEVELOPMENT ONLY",
            decision="NO TRADE",
            entries_enabled=False,
        )

    def test_forecast_summary(self):
        result = assess_qualification(self.report)
        comparison = result["checks"]["forecast_comparison"]

        self.assertEqual(
            comparison["all_rows"]["evaluated_rows"], 300
        )
        self.assertEqual(
            comparison["non_overlapping"]["evaluated_rows"], 5
        )
        self.assertEqual(
            comparison["all_rows"]["beats_both_references"], 1
        )

    def test_cli_dispatch_and_incomplete_chronology(self):
        digest = json_digest(self.report)
        with patch("trading.qualification.read_strategy_experiment", return_value=self.report) as read, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["strategy-qualification", digest]), 0)
        read.assert_called_once_with(digest)
        result = json.loads(out.getvalue())
        self.assertEqual(result["candidate"], "test_candidate")
        self.assertEqual(result["checks"]["walk_forward"]["status"], "INSUFFICIENT DATA")
        self.assertFalse(result["stage_a_eligible"])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["strategy-qualification", "invalid"]), 2)
        self.assertIn("SHA-256", err.getvalue())

    def test_rejects_incomplete_score_shapes(self):
        for symbols in ({}, {"NIFTY": []}, {"NIFTY": {"all_rows": {"scored_rows": 1}}}):
            report = deepcopy(self.report)
            report["folds"][0]["symbols"] = symbols
            report["folds_sha256"] = json_digest(report["folds"])
            with self.assertRaises(ValueError):
                assess_qualification(report)

    def test_good_forecasts_do_not_grant_eligibility(self):
        result = assess_qualification(self.report)

        self.assertEqual(result["qualification"], "candidate")
        self.assertFalse(result["stage_a_eligible"])
        self.assertFalse(result["stage_b_qualified"])
        self.assertFalse(result["entries_enabled"])
        self.assertEqual(result["decision"], "NO TRADE")

    def test_reproducible_assessment(self):
        first = assess_qualification(self.report)
        second = assess_qualification(self.report)

        self.assertEqual(first, second)

        payload = dict(first)
        digest = payload.pop("qualification_sha256")
        self.assertEqual(digest, json_digest(payload))

    def test_rejects_modified_folds(self):
        report = deepcopy(self.report)
        report["folds"][0]["evaluation"] = "2026-03-10"

        with self.assertRaises(ValueError):
            assess_qualification(report)

    def test_rejects_enabled_entries(self):
        report = dict(self.report, entries_enabled=True)

        with self.assertRaises(ValueError):
            assess_qualification(report)

    def test_rejects_non_development_evidence(self):
        report = dict(self.report, evidence="QUALIFIED")

        with self.assertRaises(ValueError):
            assess_qualification(report)

    def test_rejects_empty_folds(self):
        report = dict(
            self.report,
            folds=[],
            folds_sha256=json_digest([]),
        )

        with self.assertRaises(ValueError):
            assess_qualification(report)

    def test_rejects_invalid_forecast_errors(self):
        for value in ("NaN", "Infinity", "-0.001", "invalid", True):
            with self.subTest(value=value):
                report = deepcopy(self.report)
                score = report["folds"][0]["symbols"][
                    "NSE:NIFTY50-INDEX"
                ]["all_rows"]

                score["feature_mae"] = value
                report["folds_sha256"] = json_digest(
                    report["folds"]
                )

                with self.assertRaises(ValueError):
                    assess_qualification(report)

    def test_rejects_invalid_row_counts(self):
        for count in (0, -1, True, "300"):
            with self.subTest(count=count):
                report = deepcopy(self.report)
                score = report["folds"][0]["symbols"][
                    "NSE:NIFTY50-INDEX"
                ]["all_rows"]

                score["scored_rows"] = count
                report["folds_sha256"] = json_digest(
                    report["folds"]
                )

                with self.assertRaises(ValueError):
                    assess_qualification(report)

    def test_preserves_weak_forecast_results(self):
        report = deepcopy(self.report)
        score = report["folds"][0]["symbols"][
            "NSE:NIFTY50-INDEX"
        ]["all_rows"]

        score["feature_mae"] = "0.005"
        report["folds_sha256"] = json_digest(report["folds"])

        result = assess_qualification(report)
        comparison = result["checks"]["forecast_comparison"]

        self.assertEqual(
            comparison["all_rows"]["beats_both_references"], 0
        )
        self.assertFalse(result["stage_a_eligible"])


if __name__ == "__main__":
    unittest.main()

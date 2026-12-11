import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from trading.__main__ import main
from trading.archive import json_digest
from trading.catalog import _validate_strategy_experiment
from trading.history import IST
from trading.index_sensitivity import FIXTURE_PATH, score_sensitivity_fixture, sensitivity_plan


class SensitivityTests(unittest.TestCase):
    def test_plan_only_and_input_substitution(self):
        with patch("trading.index_sensitivity.FIXTURE_PATH", Path("absent")), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["index-sensitivity-fixture", "--plan"]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["values"], [1, 3, 5])
        self.assertEqual(plan["baseline_value"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp) / "changed.json"
            changed.write_text(json.dumps(dict(plan, values=[3])), encoding="utf-8")
            with patch("trading.index_sensitivity.PLAN_PATH", changed), self.assertRaisesRegex(ValueError, "family"):
                sensitivity_plan()
            fixture = json.loads(FIXTURE_PATH.read_bytes())
            fixture["closes"]["2000-01-03"]["NSE:NIFTY50-INDEX"][0] += 1
            changed.write_text(json.dumps(fixture), encoding="utf-8")
            with patch("trading.index_sensitivity.FIXTURE_PATH", changed), \
                    patch("trading.index_sensitivity.score_sign_folds") as scorer, self.assertRaisesRegex(ValueError, "fixture"):
                score_sensitivity_fixture()
            scorer.assert_not_called()

    def test_reproduce_every_candidate_and_reference_score_from_fixture_closes(self):
        # Independent arithmetic uses exact fractions and minute offsets in the original input arrays.
        closes = json.loads(FIXTURE_PATH.read_bytes())["closes"]
        days = sorted(closes)
        report = score_sensitivity_fixture()
        self.assertEqual([v["minimum_group_rows"] for v in report["variants"]], [1, 3, 5])
        for variant in report["variants"]:
            threshold = variant["minimum_group_rows"]
            self.assertEqual([fold["evaluation"] for fold in variant["folds"]], days[1:])
            for i, fold in enumerate(variant["folds"], 1):
                self.assertEqual(fold["training"], days[:i])
                self.assertEqual(set(fold["symbols"]), set(closes[days[i]]))
                for symbol, scores in fold["symbols"].items():
                    rows = []
                    for day in days[:i+1]:
                        p = closes[day][symbol]
                        rows.append([((p[j] > p[j-1]) - (p[j] < p[j-1]),
                                      round(Fraction(p[j+60] - p[j], p[j]), 12)) for j in range(15, len(p)-60)])
                    train = [r for earlier in rows[:-1] for r in earlier]
                    mean = round(sum(y for _, y in train) / len(train), 12)
                    self.assertEqual(scores["training_rows"], len(train))
                    opening = datetime.fromisoformat(days[i-1] + "T09:15:00").replace(tzinfo=IST)
                    last_close = opening + timedelta(minutes=len(closes[days[i-1]][symbol]))
                    self.assertEqual(scores["training_through_utc"], last_close.astimezone(timezone.utc).isoformat())
                    forecasts, counts = {}, {}
                    for sign, name in [(-1, "negative"), (0, "zero"), (1, "positive")]:
                        ys = [y for s, y in train if s == sign]
                        counts[sign] = len(ys)
                        forecasts[sign] = round(sum(ys) / len(ys), 12) if len(ys) >= threshold else mean
                        actual = scores["groups"][name]
                        self.assertEqual((actual["training_rows"], Fraction(actual["forecast"])), (len(ys), forecasts[sign]))
                    for mode, stride in [("all_rows", 1), ("non_overlapping", 60)]:
                        sample = rows[-1][::stride]
                        actual = scores[mode]
                        self.assertEqual(actual["scored_rows"], len(sample))
                        self.assertEqual(actual["fallback_rows"], sum(counts[s] < threshold for s, _ in sample))
                        for key, errors in [("feature_mae", [abs(forecasts[s]-y) for s, y in sample]),
                                            ("prior_mean_mae", [abs(mean-y) for _, y in sample]),
                                            ("zero_mae", [abs(y) for _, y in sample])]:
                            self.assertEqual(Fraction(actual[key]), round(sum(errors)/len(sample), 12))

    def test_cli_matches_retained_comparisons_and_cannot_enter_experiment_catalog(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["index-sensitivity-fixture"]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report.pop("report_sha256"), json_digest(report))
        self.assertEqual((report["evidence"], report["decision"], report["entries_enabled"]),
                         ("SOFTWARE FIXTURE", "NO TRADE", False))
        with self.assertRaisesRegex(ValueError, "development only"):
            _validate_strategy_experiment(report)
        actual = []
        for variant in report["variants"]:
            self.assertEqual(json_digest(variant["folds"]), variant["folds_sha256"])
            for fold in variant["folds"]:
                for symbol, result in sorted(fold["symbols"].items()):
                    for sampling in ("all_rows", "non_overlapping"):
                        row = dict(minimum_group_rows=variant["minimum_group_rows"], session=fold["evaluation"],
                                   symbol=symbol, sampling=sampling, **result[sampling])
                        actual.append({k: str(v) for k, v in row.items()})
        with FIXTURE_PATH.with_name("index_sensitivity_scores_v1.csv").open(newline="", encoding="utf-8") as f:
            self.assertEqual(actual, list(csv.DictReader(f)))

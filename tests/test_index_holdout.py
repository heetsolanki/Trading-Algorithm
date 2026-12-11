import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from trading.archive import digest, json_digest
from trading.calendar import Session
from trading.history import SYMBOLS
from trading.index_experiment import experiment_plan, run_experiment
from trading.index_holdout import FIXTURE_PROTOCOL, score_index_holdout_fixture


@contextmanager
def frozen_fixture_report():
    # The experiment runner uses this test-only specification and its own fixture row digest.
    days = ["2026-03-05", "2026-03-06"]
    pins = {day: json_digest(["test", day]) for day in days}
    rows = []
    for day in days:
        for symbol in sorted(SYMBOLS.values()):
            targets = ["0.1", "0.3"] if symbol == SYMBOLS["NIFTY"] else ["-0.05", "-0.15"]
            for minute, (sign, target) in enumerate(zip(["0", "0.01"], targets, strict=True)):
                rows.append(dict(session=day, symbol=symbol, features=dict(simple_return=sign),
                                 anchor_available_at_utc=f"{day}T04:0{minute}:00+00:00",
                                 outcome_available_at_utc=f"{day}T05:0{minute}:00+00:00", realized_return=target))
    spec = dict(experiment_plan()["specification"], sessions=pins, source="SOFTWARE FIXTURE",
                experiment="test_index_sign", as_of=days[-1] + "T10:00:00+00:00",
                archive_inventory_sha256=json_digest([]), archive_receipts=[], research_rows_sha256=json_digest(rows))
    research = dict(rows=rows, rows_sha256=json_digest(rows), sessions=[
        dict(session=d, replay_id=pins[d], event_count=154) for d in days], source=spec["source"],
        bar_minutes=1, as_of_utc=spec["as_of"], availability="modeled candle close", window_bars=15, horizon_minutes=60)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fixture.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        with patch("trading.index_experiment.SPEC_PATH", path), patch("trading.index_experiment.SPEC_SHA256", json_digest(spec)), \
                patch("trading.index_experiment._development_rows", return_value=research):
            yield run_experiment(Path(tmp))


def fixture_input():
    events = []
    calendar = {}
    for day in [date(2026, 3, 16), date(2026, 3, 17)]:
        session = Session(day, "special", time(9, 15), time(10, 32), "fixture")
        calendar[day] = session
        for minute, start in enumerate(session.minutes()):
            opened = datetime.fromtimestamp(start, timezone.utc)
            for symbol in sorted(SYMBOLS.values()):
                events.append(dict(symbol=symbol, start_utc=opened.isoformat(),
                                   available_at_utc=(opened + timedelta(minutes=1)).isoformat(),
                                   close="125" if symbol == SYMBOLS["BANKNIFTY"] and minute == 76 else "100"))
    return calendar, dict(events=events, as_of_utc=events[-1]["available_at_utc"], source="SOFTWARE FIXTURE", bar_minutes=1)


def fixture_plan(report, sealed):
    return dict(format_version=1, experiments=[json_digest(report)], first_session="2026-03-16",
                last_session="2026-03-17", dataset_sha256=digest(sealed), protocol=dict(FIXTURE_PROTOCOL))


class IndexHoldoutTests(unittest.TestCase):
    def setUp(self):
        self.report = self.enterContext(frozen_fixture_report())
        self.enterContext(patch("trading.index_holdout.read_strategy_experiment", return_value=self.report))
        self.calendar, self.payload = fixture_input()

    def score(self, **plan_changes):
        sealed = json.dumps(self.payload).encode()
        manifest = dict(fixture_plan(self.report, sealed), **plan_changes)
        result = score_index_holdout_fixture(manifest, sealed, calendar=self.calendar)
        return result[json_digest(self.report)]

    def test_fixed_forecasts_and_reference_arithmetic_for_both_sampling_rules(self):
        result = self.score()
        self.assertFalse(result["entries_enabled"])
        self.assertEqual(result["evidence"], "SOFTWARE FIXTURE")
        self.assertEqual(result["fitted_fold"], "2026-03-06")
        self.assertEqual(set(result["scores"]), {"2026-03-16", "2026-03-17"})
        for scores in result["scores"].values():
            for symbol, expected in [(SYMBOLS["NIFTY"], ("0.100000000000", "0.200000000000", "0.000000000000")),
                                     (SYMBOLS["BANKNIFTY"], ("0.175000000000", "0.225000000000", "0.125000000000"))]:
                score = scores[symbol]["all_rows"]
                self.assertEqual(score["scored_rows"], 2)
                self.assertEqual(tuple(score[k] for k in ("feature_mae", "prior_mean_mae", "zero_mae")), expected)
                self.assertEqual(scores[symbol]["non_overlapping"]["scored_rows"], 1)
            bank = scores[SYMBOLS["BANKNIFTY"]]["non_overlapping"]
            self.assertEqual((bank["feature_mae"], bank["prior_mean_mae"], bank["zero_mae"]),
                             ("0.050000000000", "0.100000000000", "0.000000000000"))
        self.payload["events"][-1]["close"] = "150"
        changed = self.score()
        first, second = sorted(result["scores"])
        self.assertEqual(changed["scores"][first], result["scores"][first])
        before, after = [r["scores"][second][SYMBOLS["BANKNIFTY"]]["all_rows"] for r in (result, changed)]
        self.assertEqual(before["predictions_sha256"], after["predictions_sha256"])
        self.assertNotEqual(before["feature_mae"], after["feature_mae"])

    def test_rejects_wrong_symbol_unordered_or_incomplete_sessions_and_early_cutoff(self):
        for mutation in ("symbol", "order", "missing minute", "missing day", "extra minute", "availability", "cutoff", "source"):
            self.calendar, self.payload = fixture_input()
            events = self.payload["events"]
            if mutation == "symbol":
                events[0]["symbol"] = events[1]["symbol"]
            elif mutation == "order":
                events[0], events[1] = events[1], events[0]
            elif mutation == "missing minute":
                del events[12:14]
            elif mutation == "missing day":
                del events[154:]
            elif mutation == "extra minute":
                events.extend(events[-2:])
            elif mutation == "availability":
                events[0]["available_at_utc"] = events[0]["start_utc"]
            elif mutation == "cutoff":
                self.payload["as_of_utc"] = events[-1]["start_utc"]
            else:
                self.payload["source"] = "FYERS"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.score()

    def test_rejects_unreviewed_dates_protocol_changed_forecasts_and_training_overlap(self):
        with self.assertRaisesRegex(ValueError, "protocol"):
            self.score(protocol=dict(FIXTURE_PROTOCOL, metric="win rate"))
        with self.assertRaisesRegex(ValueError, "digest"):
            self.score(dataset_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "development"):
            self.score(first_session="2026-03-06")
        with self.assertRaisesRegex(ValueError, "Calendar coverage"):
            self.score(last_session="2026-03-18")
        fit = self.report["folds"][-1]["symbols"][SYMBOLS["NIFTY"]]
        fit["groups"]["negative"]["forecast"] = "9"
        with self.assertRaisesRegex(ValueError, "fallback"):
            self.score()
        fit["training_through_utc"] = self.payload["as_of_utc"]
        with self.assertRaisesRegex(ValueError, "training"):
            self.score()

    def test_missing_sign_uses_frozen_prior_and_holiday_requires_no_bars(self):
        # A lower anchor close selects the sign absent from both indices' training fixtures.
        self.payload["events"][30]["close"] = "80"
        holiday = date(2026, 3, 18)
        self.calendar[holiday] = Session(holiday, "holiday", None, None, "fixture")
        scores = self.score(last_session=str(holiday))["scores"]
        self.assertNotIn(str(holiday), scores)
        result = scores["2026-03-16"][sorted(SYMBOLS.values())[0]]["non_overlapping"]
        self.assertEqual(result["fallback_rows"], 1)
        self.assertEqual(result["feature_mae"], result["prior_mean_mae"])

    def test_rejects_session_without_a_mature_post_warmup_label(self):
        day = date(2026, 3, 17)
        self.calendar[day] = Session(day, "special", time(9, 15), time(10, 30), "fixture")
        del self.payload["events"][-4:]
        with self.assertRaisesRegex(ValueError, "No mature outcome"):
            self.score()

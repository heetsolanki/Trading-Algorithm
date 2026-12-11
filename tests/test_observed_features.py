"""Opt-in read-only cross-checks against the owner's pinned March 2026 evidence."""

import contextlib
import csv
import hashlib
import io
import json
import math
import os
import statistics
import unittest
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pyarrow.parquet as pq

from trading.__main__ import main


PINS = ("da9e2761837b7557e0f8250765548fd9609bef4dca81877be4edd7d10cd3c32f",
        "1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6")
TIMEFRAME_PINS = {
    1: PINS,
    3: ("75f7dd573b9e0d038d7e716851a404216497ce2c74c4f2ed686755132d021d58",
        "efb24b34543a6d3d545d69c3c01b584cbf33b631c4e06e8d40a1a1af14a14c21"),
    5: ("3650e2392ae42416f41d5a962287ffb21d21da7cf6a8af2d83b8096e7b4cbfe0",
        "e4da1ecf814437a517efeb865372cce5bdbf6c5bad3fa74342f0ea7247b6afbf"),
    15: ("46f868a0ce52894e64471f91c84c92ee2a9310b2c6ef34bbc25ba6833a1156cc",
         "e10d7bdd7d5d5e0b7895e72bc7a5a26b3bd58bbc429837bf5ca8c999d75b12ec"),
    30: ("5b1464710b22bc0df227d76747ab3222455fd017b1fd3969aa67b363c1ed5a4e",
         "3e1e51ceb585e268819c2b68266a50985a142540a0b10fba8abd91bea58478c5"),
}
MARCH5_PINS = {
    1: "8eb230960d3ebb06158dcaa1028b0539c32b01ed823c7d36d2018044b23e4644",
    3: "ea7eaa8ede5949abeda99dfffd0c6ccba6c037db509d030484c7f243532b0306",
    5: "c2432e5aaa5a3d797a2da33e2fd4673055e0aa81b5d9d3daf2cfbe6077f1422b",
    15: "d4048df6bd2431f215ddbc8c0bc97f47a4835d7ef629ab6c2f12ce9b770aa8f1",
    30: "300963a8c485018d95f26a362272ca6c56b9435e0dfbe0bd0f5af11951600bde",
}
THREE_DAYS = {width: (MARCH5_PINS[width], *pins) for width, pins in TIMEFRAME_PINS.items()}
FOUR_DAYS = (*THREE_DAYS[1], "a0cf6dfc3b8542461ebe703dd1aa44e84965ebfabe033747567c46a6853bb74d")
SEVEN_DAYS = (*FOUR_DAYS,
              "d4b0e9759a0faaa9f7f5cb813d58d7b895b4347f9b8a53a14bf7ce9f64310a20",
              "e1bd006a92b77ec81bb82d21f695757c684c9361a166df18ff0b2eb8d1e59c79",
              "669992bac68bddf3d91d5de31836ec503f9c62ffe794b015b860aa3fcaf4d171")


@unittest.skipUnless(os.getenv("TRADING_TEST_OBSERVED") == "1", "requires protected March 2026 captures")
class ObservedFeaturesTests(unittest.TestCase):
    def command(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(list(args)), 0)
        return json.loads(out.getvalue())

    def test_offline_decision_against_raw_windows_and_frozen_forecasts(self):
        args = ("offline-decision", "--as-of")
        before = self.command(*args, "2026-03-09T09:15:59+05:30")
        self.assertTrue(all(v["anchor_available_at_utc"] is None for v in before["indices"].values()))
        warm = self.command(*args, "2026-03-09T09:45:59+05:30")
        self.assertTrue(all(v["regime"]["status"] == "INSUFFICIENT DATA" for v in warm["indices"].values()))
        cut = self.command(*args, "2026-03-09T09:46:00+05:30")
        self.assertEqual(cut, self.command(*args, "2026-03-09T04:16:00+00:00"))
        earlier = self.command(*args, "2026-03-05T12:00:00+05:30")
        late = self.command(*args, "2026-03-09T14:31:00+05:30")
        self.assertTrue(all(v["forecast"] is None for r in (earlier, late) for v in r["indices"].values()))
        fold = next(f for f in self.command("index-experiment")["folds"] if f["evaluation"] == "2026-03-09")
        captures = self.command("verify-catalog-replay", PINS[1])["captures"]
        for symbol, view in cut["indices"].items():
            raw = (Path("var/history") / captures[symbol]["capture_id"] / "response.bin").read_bytes()
            closes = [Decimal(b[4]) for b in json.loads(raw, parse_float=Decimal)["candles"][:31]]
            returns = [round(b / a - 1, 12) for a, b in zip(closes, closes[1:])]
            regime = view["regime"]
            self.assertEqual(Decimal(regime["trailing_return"]), round(closes[-1] / closes[15] - 1, 12))
            for block, field in ((returns[:15], "previous_return_sd"), (returns[15:], "current_return_sd")):
                self.assertEqual(Decimal(regime[field]), round(statistics.stdev(block), 12))
            group = "positive" if returns[-1] > 0 else "negative" if returns[-1] < 0 else "zero"
            self.assertEqual(view["forecast"]["index_return"], fold["symbols"][symbol]["groups"][group]["forecast"])
            self.assertEqual(view["training_through_utc"], fold["symbols"][symbol]["training_through_utc"])
            self.assertEqual(view["training_rows"], 600)
        self.assertEqual(cut["minimum_lot_risk"]["status"], "INSUFFICIENT DATA")
        self.assertIsNone(cut["opportunity"]["expected_net_option_reward_inr"])
        self.assertEqual(cut["decision"], "NO TRADE")
        self.assertFalse(cut["entries_enabled"])

    def test_one_lot_inspection_reproduces_prior_terms_and_blocks_execution(self):
        from trading.archive import json_digest
        from trading.listings import SAMPLES
        from trading.option_daily import PRIOR_BHAV, PRIOR_DAY, PRIOR_SHA256

        file = Path("var/listings/2026-03-09") / PRIOR_BHAV
        self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(), PRIOR_SHA256)
        with zipfile.ZipFile(file) as bundle, bundle.open(PRIOR_BHAV.removesuffix(".zip")) as raw:
            rows = {r["FinInstrmNm"]: r for r in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"))
                    if r["FinInstrmNm"] in SAMPLES.values()}
        args = ["offline-decision", "--as-of", "2026-03-09T12:00:00+05:30"]
        base = self.command(*args)
        for ticker in SAMPLES.values():
            result = self.command(*args, "--inspect-lot", "NSE:" + ticker)
            self.assertEqual(result.pop("decision_sha256"), json_digest(result))
            self.assertEqual((base["format_version"], result["format_version"]), (1, 2))
            self.assertEqual(result["indices"], base["indices"])
            risk = result["minimum_lot_risk"]
            self.assertEqual(risk["prior_session_terms"], dict(session=PRIOR_DAY, source_sha256=PRIOR_SHA256,
                             instrument_id=rows[ticker]["FinInstrmId"], lot_size=int(rows[ticker]["NewBrdLotQty"]),
                             side=rows[ticker]["OptnTp"], expiry=rows[ticker]["FininstrmActlXpryDt"]))
            self.assertEqual(risk["status"], "INSUFFICIENT DATA")
            self.assertEqual(risk["source_receipts"], {})
            self.assertNotIn("net_reward_inr", risk)
            self.assertIsNone(result["opportunity"]["expected_net_option_reward_inr"])
            self.assertEqual((result["decision"], result["entries_enabled"]), ("NO TRADE", False))

    def test_three_sessions_at_each_open_and_close(self):
        expected = []
        dates = ("2026-03-05", "2026-03-06", "2026-03-09")
        pins = THREE_DAYS[1]
        for day, pin in zip(dates, pins, strict=True):
            captures = self.command("verify-catalog-replay", pin)["captures"]
            self.assertEqual(set(captures), {"NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX"})
            for symbol, capture in captures.items():
                raw = (Path("var/history") / capture["capture_id"] / "response.bin").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), capture["raw_sha256"])
                candles = json.loads(raw, parse_float=Decimal)["candles"]
                self.assertEqual(len(candles), 375)
                for epoch, *values, _ in candles:
                    start = datetime.fromtimestamp(epoch, timezone.utc)
                    self.assertEqual(start.date().isoformat(), day)
                    close = datetime.fromtimestamp(epoch + 60, timezone.utc)
                    prices = dict(zip(("open", "high", "low", "close"), (format(v, ".8f") for v in values), strict=True))
                    expected.append(dict(symbol=symbol, start_utc=start.isoformat(), available_at_utc=close.isoformat(), **prices))
        expected.sort(key=lambda r: (r["available_at_utc"], r["symbol"]))
        self.assertEqual(len({(r["start_utc"], r["symbol"]) for r in expected}), 2250)
        cutoffs = [(f"{day}T{clock}+05:30", i * 750 + count) for i, day in enumerate(dates)
                   for clock, count in (("09:15:59.999999", 0), ("09:16:00", 2),
                                        ("15:29:59.999999", 748), ("15:30:00", 750))]
        cutoffs.append(("2026-03-07T12:00:00+05:30", 1500))
        for cutoff, count in cutoffs:
            with self.subTest(cutoff=cutoff):
                report = self.command("replay-catalog-sessions", *reversed(pins), "--as-of", cutoff)
                self.assertEqual(report["events"], expected[:count])
                self.assertEqual(report["event_count"], count)
                self.assertEqual([s["replay_id"] for s in report["sessions"]], list(pins))
        # Reproduce the previously published two-session result after the archive grew.
        friday_monday = self.command("replay-catalog-sessions", *PINS, "--as-of", "2026-03-09T15:30:00+05:30")
        self.assertEqual(friday_monday["events"], expected[750:])
        self.assertEqual(friday_monday["events_sha256"], "8faff51e1b496f9a31c9bdc1e3f099e59db867ee9373046648d8bf10fc68f174")

    def test_intraday_volatility_from_original_index_bars(self):
        for width, pins in {**THREE_DAYS, 1: SEVEN_DAYS}.items():
            report = self.command("index-realized-volatility", *pins, "--as-of", "2026-03-13T15:30:00+05:30")
            by_key = {(r["session"], r["symbol"]): r for r in report["rows"]}
            self.assertEqual(len(by_key), 2 * len(pins))
            for pin in pins:
                receipt = self.command("verify-catalog-replay", pin)
                for symbol, cap in receipt["captures"].items():
                    raw = (Path("var/history") / cap["capture_id"] / "response.bin").read_bytes()
                    bars = json.loads(raw, parse_float=Decimal)["candles"]
                    day = datetime.fromtimestamp(bars[0][0], timezone.utc).date().isoformat()
                    closes = [Decimal(bars[0][1]), *(Decimal(r[4]) for r in bars[width-1::width])]
                    rv = math.fsum(math.log1p(float((b - a) / a)) ** 2 for a, b in zip(closes, closes[1:]))
                    row = by_key[day, symbol]
                    self.assertEqual(row["observations"], len(closes) - 1)
                    self.assertAlmostEqual(float(row["realized_variance"]), rv, delta=5.01e-13)
                    self.assertAlmostEqual(float(row["realized_volatility"]), math.sqrt(rv), delta=5.01e-13)
            if width == 1:
                self.assertEqual(report["rows_sha256"], "a742c9c4af4774e70ce1159c62a6ab600e5dbcce06d8ed9aebe7910c9ce33730")
        for cutoff, n in (("09:15:59", 0), ("09:16:00", 1), ("09:17:00", 2)):
            report = self.command("index-realized-volatility", PINS[1], "--as-of", f"2026-03-09T{cutoff}+05:30")
            self.assertEqual([r["observations"] for r in report["rows"]], [n, n] if n else [])

    def test_every_return_from_original_closes(self):
        for width, pins in THREE_DAYS.items():
            with self.subTest(minutes=width):
                self.check_returns(width, pins)
        early = self.command("index-returns", *PINS, "--as-of", "2026-03-09T09:17:00+05:30")
        full = self.command("index-returns", *PINS, "--as-of", "2026-03-09T15:30:00+05:30")
        self.assertEqual(full["rows_sha256"], "490bddcd7f46cb8642e47fa8172860c04c9f5524fd9b4c0ba2896ebfd38846bf")
        self.assertEqual(early["rows"], full["rows"][:754])

    def check_returns(self, width, pins):
        expected = {}
        for pin in pins:
            receipt = self.command("verify-catalog-replay", pin)
            for symbol, cap in receipt["captures"].items():
                raw = (Path("var/history") / cap["capture_id"] / "response.bin").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), cap["raw_sha256"])
                prior = None
                minutes = json.loads(raw, parse_float=Fraction)["candles"]
                for epoch, _, _, _, close, _ in minutes[width-1::width]:
                    close = Fraction(close)
                    available = datetime.fromtimestamp(epoch + 60, timezone.utc).isoformat()
                    ret = round(close / prior - 1, 12) if prior is not None else None
                    expected[symbol, available] = (close, ret)
                    prior = close
        full = self.command("index-returns", *pins, "--as-of", "2026-03-09T15:30:00+05:30")
        actual = {(r["symbol"], r["available_at_utc"]):
                  (Fraction(r["close"]), None if r["simple_return"] is None else Fraction(r["simple_return"]))
                  for r in full["rows"]}
        self.assertEqual(actual, expected)
        series = 2 * len(pins)
        count = series * (375 // width)
        self.assertEqual((full["row_count"], full["available_returns"]), (count, count - series))

    def test_every_paired_window(self):
        for width, pins in THREE_DAYS.items():
            with self.subTest(minutes=width):
                self.check_paired_window(width, pins, 5)
        report = self.check_paired_window(1, PINS, 15)
        self.assertEqual(report["rows_sha256"], "9d1c3bdc8eaadf7eb72dc1dc1dfbea11c4517f96e144d72e047a9847a8e9d5ae")
        self.check_paired_window(1, THREE_DAYS[1], 15)
        early = self.command("index-relationships", *PINS, "--as-of", "2026-03-09T09:31:00+05:30",
                             "--window-bars", "15")
        self.assertEqual(early["rows"], report["rows"][:391])

    def check_paired_window(self, width, pins, window):
        cutoff = "2026-03-09T15:30:00+05:30"
        source = self.command("index-returns", *pins, "--as-of", cutoff)
        report = self.command("index-relationships", *pins, "--as-of", cutoff, "--window-bars", str(window))
        self.assertEqual(report["input_returns_sha256"], source["rows_sha256"])
        by_key = {(r["available_at_utc"], r["symbol"]): r["simple_return"] for r in source["rows"]}
        daily = 375 // width
        self.assertEqual(report["row_count"], len(pins) * daily)
        for start in range(0, len(pins) * daily, daily):
            xs, ys = [], []
            for i, row in enumerate(report["rows"][start:start+daily]):
                ts = row["available_at_utc"]
                x, y = (by_key[ts, symbol] for symbol in ("NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX"))
                if i:
                    self.assertEqual(Fraction(row["bank_minus_nifty_return"]), Fraction(y) - Fraction(x))
                    xs.append(float(x))
                    ys.append(float(y))
                else:
                    self.assertIsNone(row["bank_minus_nifty_return"])
                self.assertEqual(row["window_observations"], min(i, window))
                if i < window:
                    for field in ("nifty_return_sd", "banknifty_return_sd", "pearson_correlation"):
                        self.assertIsNone(row[field])
                else:
                    for field, estimate in (("nifty_return_sd", statistics.stdev(xs[-window:])),
                                            ("banknifty_return_sd", statistics.stdev(ys[-window:])),
                                            ("pearson_correlation", statistics.correlation(xs[-window:], ys[-window:]))):
                        self.assertAlmostEqual(float(row[field]), estimate, delta=5.1e-13)
        return report

    def test_every_option_and_index_move_from_original_responses(self):
        full = self.command("option-price-moves", "--as-of", "2026-03-09T15:30:00+05:30")
        expected = {}
        for symbol, evidence in full["inputs"].items():
            name = {"NSE:NIFTY50-INDEX": "NIFTY", "NSE:NIFTYBANK-INDEX": "BANKNIFTY"}[evidence["index_symbol"]]
            option_folder = Path("var/expired-options/listed") / full["listing_capture_id"] / name / evidence["option_capture_id"]
            index_folder = Path("var/history") / evidence["index_capture_id"]
            sources = []
            for folder in (option_folder, index_folder):
                manifest = (folder / "manifest.json").read_bytes()
                self.assertEqual(hashlib.sha256(manifest).hexdigest(), folder.name)
                raw = (folder / "response.bin").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), json.loads(manifest)["raw_sha256"])
                sources.append(json.loads(raw, parse_float=Fraction)["candles"])
            previous = None
            for option, index in zip(*sources, strict=True):
                self.assertEqual(option[0], index[0])
                prices = (Fraction(option[4]), Fraction(index[4]))
                start = datetime.fromtimestamp(option[0], timezone.utc).isoformat()
                end = datetime.fromtimestamp(index[0] + 60, timezone.utc).isoformat()
                returns = tuple(round(c / p - 1, 12) for c, p in zip(prices, previous)) if previous else (None, None)
                expected[end, symbol] = (start, evidence["index_symbol"], *prices, *returns)
                previous = prices
        self.assertEqual(len(expected), 750)
        self.assertEqual(full["row_count"], 750)
        for key, row in zip(sorted(expected), full["rows"], strict=True):
            self.assertEqual((row["available_at_utc"], row["option_symbol"]), key)
            values = tuple(None if row[k] is None else Fraction(row[k])
                           for k in ("option_close", "index_close", "option_return", "index_return"))
            self.assertEqual((row["start_utc"], row["index_symbol"], *values), expected[key])
        for cutoff, size in (("09:15:59.999999", 0), ("09:16:00", 2), ("12:00:00", 330)):
            result = self.command("option-price-moves", "--as-of", f"2026-03-09T{cutoff}+05:30")
            self.assertEqual(result["rows"], full["rows"][:size])

    def test_banknifty_future_reference_against_owner_archive(self):
        result = self.command("verify-banknifty-future")
        self.assertEqual((result["instrument_id"], result["symbol"], result["expiry"]),
                         ("51701", "NSE:BANKNIFTY26MARFUT", "2026-03-30"))
        root = Path("var/expired-options/futures") / result["listing_capture_id"] / "BANKNIFTY"
        self.assertTrue(result["reference_verified"])
        self.assertEqual(result["capture_id"], "a274da0d29c4916f6636c9377f03d2875859f65f69dc7df505bc15dbca32b074")
        self.assertEqual(result["aligned_parquet"]["parquet_sha256"],
                         "a76edec6c2ac82c21fbd191d0ceead7a37661cbb5e9ac8c6a5c33570e6a7a5f9")
        raw = (root / result["capture_id"] / "response.bin").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), result["raw_sha256"])
        candles = json.loads(raw, parse_float=Decimal)["candles"]
        aligned = pq.ParquetFile(result["aligned_parquet"]["path"]).read()
        self.assertEqual(aligned["start_utc"].cast("int64").to_pylist(), [r[0] * 1000 for r in candles])
        self.assertEqual(aligned["available_at_utc"].cast("int64").to_pylist(), [(r[0] + 60) * 1000 for r in candles])
        self.assertEqual(aligned["future_close"].to_pylist(), [r[4] for r in candles])
        self.assertEqual(result["matched_minutes"], 375)
        premium = self.command("banknifty-futures-premium", "--as-of", "2026-03-09T15:30:00+05:30")
        self.assertEqual(premium["rows_sha256"], "70792c040ab57e6cefafacf410ae11c3d9d70a59e6f9e6a8eac4672b0aef4cc0")
        index_raw = (Path("var/history") / premium["index_capture_id"] / "response.bin").read_bytes()
        index_bars = json.loads(index_raw, parse_float=Decimal)["candles"]
        for tick, future, index in zip(premium["rows"], candles, index_bars, strict=True):
            self.assertEqual(future[0], index[0])
            self.assertEqual(tick["available_at_utc"], datetime.fromtimestamp(index[0] + 60, timezone.utc).isoformat())
            self.assertEqual(Decimal(tick["future_minus_index_points"]), Decimal(future[4]) - Decimal(index[4]))
        for cutoff, size in (("09:15:59.999999", 0), ("09:16:00", 1), ("12:00:00", 165)):
            early = self.command("banknifty-futures-premium", "--as-of", f"2026-03-09T{cutoff}+05:30")
            self.assertEqual(early["rows"], premium["rows"][:size])

    def test_weekly_reference_last_prices_against_nse_and_raw_receipts(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["verify-nifty-weekly-references"]), 1)
        result = json.loads(out.getvalue())
        self.assertFalse(result["prices_verified"])
        self.assertNotIn("aligned_parquet", result)
        root = Path("var/expired-options/weekly-references") / result["listing_capture_id"]
        name = "BhavCopy_NSE_FO_0_0_0_20260309_F_0000.csv"
        with zipfile.ZipFile(Path("var/listings/2026-03-09") / (name + ".zip")) as archive, archive.open(name) as f:
            rows = {"NSE:" + row["FinInstrmNm"]: row for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))
                    if "NSE:" + row["FinInstrmNm"] in result["contracts"]}
        expected = {"23950CE": "-0.25", "23950PE": "-1.10", "24050CE": "2.20", "24050PE": "-0.05"}
        self.assertEqual(len(result["contracts"]), 4)
        for leg, difference in expected.items():
            symbol = "NSE:NIFTY26310" + leg
            report = result["contracts"][symbol]
            raw = (root / leg / report["capture_id"] / "response.bin").read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), report["raw_sha256"])
            bars = json.loads(raw, parse_float=Decimal)["candles"]
            row = rows[symbol]
            self.assertEqual(len(bars), report["matched_minutes"])
            self.assertEqual((bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars)),
                             tuple(Decimal(row[k]) for k in ("OpnPric", "HghPric", "LwPric")))
            self.assertEqual(bars[-1][4] - Decimal(row["LastPric"]), Decimal(difference))
            self.assertNotEqual(bars[-1][4], Decimal(row["ClsPric"]))
            self.assertEqual(report["nse_daily_price_matches"], dict(open=True, high=True, low=True, last=False))

    def test_option_pricing_metadata_against_raw_responses(self):
        audit = self.command("audit-option-pricing-inputs")
        self.assertEqual(audit["model_status"], "INSUFFICIENT DATA")
        self.assertFalse(audit["historical_publication_time_verified"])
        self.assertEqual(len(audit["options"]), 2)
        for name, symbol, instrument, strike, expiry, lot in (
                ("NIFTY", "NSE:NIFTY2631024000CE", "45473", 24000, "2026-03-10", 65),
                ("BANKNIFTY", "NSE:BANKNIFTY26MAR56000CE", "52474", 56000, "2026-03-30", 30)):
            sample = audit["options"][symbol]
            schedule = sample["expiry_schedule"]
            expected = (1, 1, "2026-03-11") if name == "NIFTY" else (21, 14, "2026-04-02")
            self.assertEqual((schedule["calendar_days_to_expiry"], schedule["scheduled_trade_dates_after_session_through_expiry"],
                              schedule["scheduled_settlement_for_expiry_trade_date"]), expected)
            self.assertEqual((sample["nse_instrument_id"], Decimal(sample["strike"]), sample["expiry_date"],
                              sample["lot_size"], sample["side"]), (instrument, strike, expiry, lot, "CE"))
            option = Path("var/expired-options/listed") / audit["listing_capture_id"] / name
            for source, root in (("index", Path("var/history")), ("option", option)):
                folder = root / sample[source + "_capture_id"]
                receipt = json.loads((folder / "manifest.json").read_bytes())
                self.assertEqual(sample[source + "_received_utc"], receipt["received_utc"])
            raw = json.loads((option / sample["option_capture_id"] / "response.bin").read_bytes())
            self.assertEqual(sample["greeks_at"], raw["greeks_at"])
            candles = raw["candles"]
            estimates = ["implied_volatility", "delta", "gamma", "theta", "vega"]
            positions = [raw["columns"].index(f) for f in estimates]
            self.assertEqual(sample["estimate_null_counts"], {
                f: sum(r[i] is None for r in candles) for f, i in zip(estimates, positions, strict=True)})
            self.assertEqual(sample["complete_estimate_minutes"], sum(all(r[i] is not None for i in positions) for r in candles))
            self.assertEqual(sample["matched_minutes"], len(candles))
            for key, candle in (("first_modeled_close_utc", candles[0]), ("last_modeled_close_utc", candles[-1])):
                self.assertEqual(sample[key], datetime.fromtimestamp(candle[0] + 60, timezone.utc).isoformat())

    def test_matured_outcomes_from_raw_prices(self):
        raw_by_day = {}
        for pin in THREE_DAYS[1]:
            for symbol, cap in self.command("verify-catalog-replay", pin)["captures"].items():
                raw = (Path("var/history") / cap["capture_id"] / "response.bin").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), cap["raw_sha256"])
                raw_by_day[pin, symbol] = json.loads(raw, parse_float=Fraction)["candles"]
        for width, horizon in ((1, 1), (1, 5), (1, 15), (1, 60), (1, 180), (30, 60)):
            with self.subTest(width=width, horizon=horizon):
                expected = []
                for (_, symbol), minutes in raw_by_day.items():
                    closes = minutes[width-1::width]
                    for anchor, end in zip(closes, closes[horizon//width:]):
                        a = datetime.fromtimestamp(anchor[0] + 60, timezone.utc).isoformat()
                        b = datetime.fromtimestamp(end[0] + 60, timezone.utc).isoformat()
                        p, q = Fraction(anchor[4]), Fraction(end[4])
                        expected.append((b, symbol, a, p, q, round(q / p - 1, 12)))
                args = ("index-outcomes", *THREE_DAYS[width], "--horizon-minutes", str(horizon), "--as-of")
                full = self.command(*args, "2026-03-09T15:30:00+05:30")
                self.assertEqual([(r["outcome_available_at_utc"], r["symbol"], r["anchor_available_at_utc"],
                                   Fraction(r["anchor_close"]), Fraction(r["outcome_close"]), Fraction(r["realized_return"]))
                                  for r in full["rows"]], sorted(expected))
                early = self.command(*args, "2026-03-09T12:15:59.999999+05:30")
                self.assertEqual(early["rows"], [r for r in full["rows"]
                                 if datetime.fromisoformat(r["outcome_available_at_utc"]) <=
                                 datetime.fromisoformat("2026-03-09T12:15:59.999999+05:30")])

    def test_research_rows_align_features_at_anchor_and_wait_for_maturity(self):
        common = (*THREE_DAYS[1], "--as-of", "2026-03-09T15:30:00+05:30")
        returns = self.command("index-returns", *common)
        pairs = self.command("index-relationships", *common, "--window-bars", "15")
        outcomes = self.command("index-outcomes", *common, "--horizon-minutes", "60")
        feature_by_key = {(r["session"], r["symbol"], r["available_at_utc"]): r["simple_return"] for r in returns["rows"]}
        complete = {(r["session"], r["available_at_utc"]): r for r in pairs["rows"] if r["window_observations"] == 15}
        args = ("index-research-rows", "--horizon-minutes", "60", "--window-bars", "15")
        report = self.command(*args, *common)
        self.assertEqual((report["matured_outcomes"], report["excluded_warmup"], report["row_count"]), (1890, 90, 1800))
        eligible = [r for r in outcomes["rows"] if (r["session"], r["anchor_available_at_utc"]) in complete]
        for row, label in zip(report["rows"], eligible, strict=True):
            for key in ("session", "symbol", "anchor_available_at_utc", "outcome_available_at_utc", "realized_return"):
                self.assertEqual(row[key], label[key])
            day, anchor, symbol = label["session"], label["anchor_available_at_utc"], label["symbol"]
            expected = {k: complete[day, anchor][k] for k in ("bank_minus_nifty_return", "nifty_return_sd",
                                                               "banknifty_return_sd", "pearson_correlation")}
            expected["simple_return"] = feature_by_key[day, symbol, anchor]
            self.assertEqual(row["features"], expected)
        for cutoff, count in (("2026-03-05T10:30:59.999999", 0), ("2026-03-05T10:31:00", 2),
                              ("2026-03-06T10:30:59.999999", 600), ("2026-03-09T10:31:00", 1202)):
            early = self.command(*args, *THREE_DAYS[1], "--as-of", cutoff + "+05:30")
            self.assertEqual(early["rows"], report["rows"][:count])

    def test_reference_forecasts_and_errors_match_prior_sessions_raw_closes(self):
        pins = SEVEN_DAYS
        args = ("index-baseline", *reversed(pins), "--window-bars", "15", "--horizon-minutes", "60", "--as-of")
        report = self.command(*args, "2026-03-13T15:30:00+05:30")
        self.assertEqual((report["scored_rows"], report["decision"], report["entries_enabled"]),
                         (3600, "NO TRADE", False))
        self.assertEqual([f["replay_id"] for f in report["folds"]], list(pins))
        disjoint = self.command(*args, "2026-03-13T15:30:00+05:30", "--non-overlapping")
        self.assertEqual(disjoint["research_rows_sha256"], report["research_rows_sha256"])
        self.assertEqual(disjoint["scored_rows"], 60)
        prior = {}
        for i, (pin, fold) in enumerate(zip(pins, report["folds"], strict=True)):
            for symbol, capture in self.command("verify-catalog-replay", pin)["captures"].items():
                raw = (Path("var/history") / capture["capture_id"] / "response.bin").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), capture["raw_sha256"])
                candles = json.loads(raw, parse_float=Fraction)["candles"]
                closes = [Fraction(c[4]) for c in candles]
                outcomes = [round(closes[j+60] / closes[j] - 1, 12) for j in range(15, len(closes)-60)]
                history = prior.setdefault(symbol, [])
                metrics = fold["symbols"][symbol]
                sampled = disjoint["folds"][i]["symbols"][symbol]
                for key in ("training_rows", "training_through_utc", "mean_forecast", "eligible_outcomes"):
                    self.assertEqual(sampled[key], metrics[key])
                self.assertEqual(sampled["selected_outcomes"], 5)
                intervals = [
                    [datetime.fromtimestamp(candles[k][0] + 60, timezone.utc).isoformat() for k in (j, j + 60)]
                    for j in range(15, len(closes) - 60, 60)
                ]
                encoded = json.dumps(intervals, separators=(",", ":")).encode()
                self.assertEqual(sampled["intervals_sha256"], hashlib.sha256(encoded).hexdigest())
                self.assertEqual((metrics["training_rows"], metrics["eligible_outcomes"]), (300*i, 300))
                if history:
                    average = round(statistics.mean(history), 12)
                    self.assertEqual(Fraction(metrics["mean_forecast"]), average)
                    self.assertEqual(Fraction(metrics["zero_forecast_mae"]), round(statistics.mean(map(abs, outcomes)), 12))
                    self.assertEqual(Fraction(metrics["mean_forecast_mae"]),
                                     round(statistics.mean(abs(y - average) for y in outcomes), 12))
                    subset = outcomes[::60]
                    self.assertEqual(Fraction(sampled["zero_forecast_mae"]), round(statistics.mean(map(abs, subset)), 12))
                    self.assertEqual(Fraction(sampled["mean_forecast_mae"]),
                                     round(statistics.mean(abs(y - average) for y in subset), 12))
                    prior_close = report["folds"][i-1]["session"] + "T10:00:00+00:00"
                    self.assertEqual(metrics["training_through_utc"], prior_close)
                else:
                    for field in ("mean_forecast", "mean_forecast_mae", "zero_forecast_mae", "training_through_utc"):
                        self.assertIsNone(metrics[field])
                history.extend(outcomes)

        for cutoff, count in (("2026-03-06T10:30:59.999999", 0), ("2026-03-06T10:31:00", 2),
                              ("2026-03-07T12:00:00", 600)):
            early = self.command(*args, cutoff + "+05:30")
            self.assertEqual(early["scored_rows"], count)
            self.assertEqual(len(early["folds"]), 2)
            self.assertEqual(early["folds"][0], report["folds"][0])
            for symbol, metrics in early["folds"][1]["symbols"].items():
                self.assertEqual(metrics["mean_forecast"], report["folds"][1]["symbols"][symbol]["mean_forecast"])
                self.assertEqual(metrics["eligible_outcomes"], count // 2)
                if count == 0:
                    self.assertEqual(early["evidence"], "INSUFFICIENT DATA")
                    self.assertIsNone(metrics["mean_forecast_mae"])

        monday = self.command(*args, "2026-03-09T15:30:00+05:30")
        self.assertEqual(monday["folds_sha256"], "cdfd0d9cd03bb49e2740dc547733a5c744cf3a8a51d505848a4d1259e02e2ec7")
        self.assertEqual(monday["folds"], report["folds"][:3])
        tuesday = self.command(*args, "2026-03-10T15:30:00+05:30")
        self.assertEqual(tuesday["folds_sha256"], "cada69682826c579e46314d03054a9a26e05e2b56637fc4648189d7a9a09ec82")
        self.assertEqual(tuesday["folds"], report["folds"][:4])

    def test_disjoint_score_adds_a_second_window_only_at_its_maturity(self):
        args = ("index-baseline", *SEVEN_DAYS, "--window-bars", "15", "--horizon-minutes", "60",
                "--non-overlapping", "--as-of")
        for clock, selected in (("10:30:59.999999", 0), ("10:31:00", 1),
                                ("11:30:59.999999", 1), ("11:31:00", 2)):
            result = self.command(*args, f"2026-03-13T{clock}+05:30")
            self.assertEqual(result["scored_rows"], 50 + 2 * selected)
            for metrics in result["folds"][-1]["symbols"].values():
                self.assertEqual((metrics["training_rows"], metrics["selected_outcomes"]), (1800, selected))
                self.assertEqual(metrics["mean_forecast_mae"] is None, selected == 0)

    def test_registered_sign_forecasts_match_original_closes(self):
        report = self.command("index-experiment")
        from trading.archive import json_digest
        from trading.qualification import assess_qualification

        assessment = self.command("strategy-qualification", json_digest(report))
        self.assertEqual(assessment, assess_qualification(report))
        self.assertEqual(assessment["checks"]["walk_forward"]["verified_folds"], 6)
        comparison = assessment["checks"]["forecast_comparison"]
        self.assertEqual([comparison[m]["beats_both_references"] for m in ("all_rows", "non_overlapping")], [0, 3])
        self.assertFalse(assessment["stage_a_eligible"] or assessment["stage_b_qualified"] or assessment["entries_enabled"])
        first = report["folds"][0]
        for fields, reason in (({"training": [first["evaluation"]]}, "split"),
                               ({"replay_id": "0" * 64}, "split")):
            folds = [dict(first, **fields), *report["folds"][1:]]
            with self.assertRaisesRegex(ValueError, reason):
                assess_qualification(dict(report, folds=folds, folds_sha256=json_digest(folds)))
        symbol, values = next(iter(first["symbols"].items()))
        wrong_cutoff = dict(values, training_through_utc=first["evaluation"] + "T10:00:00+05:30")
        folds = [dict(first, symbols={**first["symbols"], symbol: wrong_cutoff}), *report["folds"][1:]]
        with self.assertRaisesRegex(ValueError, "training"):
            assess_qualification(dict(report, folds=folds, folds_sha256=json_digest(folds)))
        self.assertFalse(report["entries_enabled"])
        self.assertEqual(report["reference_folds_sha256"], "656885775e761282d17dccf9d8dfb4833eb7b7577a4d57f3a810025720a81b53")
        self.assertEqual(report["non_overlapping_reference_folds_sha256"], "6ee5b2d33cfe1ea84e5c8b1b229636bdb569ad18299373198592d204e3744a8c")
        self.assertEqual([f["replay_id"] for f in report["folds"]], list(SEVEN_DAYS[1:]))
        history = {}
        for i, pin in enumerate(SEVEN_DAYS):
            for symbol, cap in self.command("verify-catalog-replay", pin)["captures"].items():
                raw = (Path("var/history") / cap["capture_id"] / "response.bin").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), cap["raw_sha256"])
                candles = json.loads(raw, parse_float=Fraction)["candles"]
                closes = [Fraction(c[4]) for c in candles]
                daily = []
                for j in range(15, len(closes) - 60):
                    feature = round(closes[j] / closes[j-1] - 1, 12)
                    sign = "zero" if not feature else ("positive" if feature > 0 else "negative")
                    y = round(closes[j+60] / closes[j] - 1, 12)
                    times = [datetime.fromtimestamp(candles[k][0] + 60, timezone.utc).isoformat() for k in (j, j+60)]
                    daily.append((sign, y, times))
                prior = history.setdefault(symbol, [])
                if prior:
                    result = report["folds"][i-1]["symbols"][symbol]
                    mean = round(statistics.mean(y for _, y, _ in prior), 12)
                    predictions = {}
                    for sign in ("negative", "zero", "positive"):
                        labels = [y for s, y, _ in prior if s == sign]
                        predictions[sign] = round(statistics.mean(labels), 12) if labels else mean
                        group = result["groups"][sign]
                        self.assertEqual((group["training_rows"], Fraction(group["forecast"])),
                                         (len(labels), predictions[sign]))
                    for key, step in (("all_rows", 1), ("non_overlapping", 60)):
                        sample = daily[::step]
                        self.assertEqual(result[key]["scored_rows"], len(sample))
                        errors = [abs(y - predictions[s]) for s, y, _ in sample]
                        self.assertEqual(Fraction(result[key]["feature_mae"]), round(statistics.mean(errors), 12))
                        issued = []
                        for s, _, times in sample:
                            p = predictions[s]
                            issued.append([*times, format(Decimal(p.numerator) / Decimal(p.denominator), ".12f")])
                        encoded = json.dumps(issued, separators=(",", ":")).encode()
                        self.assertEqual(result[key]["predictions_sha256"], hashlib.sha256(encoded).hexdigest())
                prior.extend(daily)

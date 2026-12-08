"""Test fixtures for a two-index, two-option historical session."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pyarrow.parquet as pq

from trading.alignment import LISTING_CAPTURE, SESSION, option_session
from trading.archive import digest, save_capture
from trading.expired_option import CORE, inspect_response
from trading.history import HistoryRequest
from trading.listings import SAMPLES
from trading.option_daily import (_listed_future, banknifty_future_prices, banknifty_futures_premium,
                                  nifty_closing_minute, nifty_weekly_reference_prices,
                                  option_price_moves, option_pricing_inputs)


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.minutes = list(SESSION.minutes())
        self.rows = [[ts, 1, 5, 1, 2, i] for i, ts in enumerate(self.minutes)]
        for name in SAMPLES:
            save_capture(self.root / "index", HistoryRequest(name, SESSION.day),
                         json.dumps(dict(s="ok", candles=self.rows)).encode())
        report = {name: dict(fyers_sample="NSE:" + symbol) for name, symbol in SAMPLES.items()}
        listing = patch("trading.alignment.verify_discovery", return_value=dict(report=report))
        listing.start()
        self.addCleanup(listing.stop)

    def run_session(self, capture):
        return option_session(self.root / "index", self.root / "options", self.root, capture=capture)

    def response(self, params, **kwargs):
        rows = [r + [100, 15, 1, 0, -1, 2] for r in self.rows]
        rows[0][-1] = None
        return json.dumps(dict(s="ok", schema_version=1, symbol=params["symbol"], resolution="1",
                               greeks_at="candle_close", candles=rows,
                               columns=["timestamp", "open", "high", "low", "close", "volume",
                                        "open_interest", "iv", "delta", "gamma", "theta", "vega"])).encode()

    def test_resume_and_reconcile_every_value(self):
        def interrupted(params, **kwargs):
            if params["symbol"] == "NSE:" + SAMPLES["BANKNIFTY"]:
                raise ValueError("request interrupted")
            return self.response(params)

        with patch("trading.expired_option.fetch_sdk_history", side_effect=interrupted):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                self.run_session(True)
        self.assertFalse(self.run_session(False)["both_aligned"])
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response) as fetch:
            result = self.run_session(True)
            self.assertEqual(result, self.run_session(False))
            self.assertEqual(result, self.run_session(True))
            fetch.assert_called_once()
        self.assertTrue(result["both_aligned"])
        pair = result["pairs"]["BANKNIFTY"]
        path = Path(pair["paired_parquet"]["path"])
        table = pq.ParquetFile(path).read()
        self.assertEqual(table["index_volume"].to_pylist(), list(range(375)))
        self.assertEqual(table["option_vega"].null_count, 1)
        self.assertEqual(table["available_at_utc"][0].value - table["start_utc"][0].value, 60000)
        self.assertEqual(table.schema.metadata[b"listing_capture_id"].decode(), LISTING_CAPTURE)
        path.write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.run_session(False)

    def test_equal_length_with_missing_and_unexpected_minutes_is_withheld(self):
        self.rows[-1][0] += 60
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response):
            result = self.run_session(True)
        self.assertFalse(result["both_aligned"])
        for pair in result["pairs"].values():
            self.assertEqual(pair["matched_minutes"], 374)
            self.assertEqual(pair["index_only_epoch"], [[self.minutes[-1], self.minutes[-1] + 60]])
            self.assertEqual(pair["option_only_epoch"], [[self.minutes[-1] + 60, self.minutes[-1] + 120]])
            self.assertNotIn("paired_parquet", pair)

    def test_price_replay_requires_qualified_daily_prices_and_complete_alignment(self):
        args = self.root / "index", self.root / "options", self.root
        cutoff = datetime.fromtimestamp(self.minutes[1] + 60, timezone.utc)
        with self.assertRaisesRegex(ValueError, "offset"):
            option_price_moves(*args, cutoff.replace(tzinfo=None))
        with self.assertRaisesRegex(ValueError, "two verified"):
            option_price_moves(*args, cutoff)
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response):
            self.run_session(True)
        # Supply only NSE price fields. The feature has no daily volume or OI input.
        prices = {f"NSE:{s}": dict(OpnPric="1", HghPric="5", LwPric="1", LastPric="2") for s in SAMPLES.values()}
        with patch("trading.option_daily._exchange_rows", return_value=prices):
            result = option_price_moves(*args, cutoff)
            self.assertEqual([r["option_return"] for r in result["rows"]], [None, None] + ["0.000000000000"] * 2)
            prices["NSE:" + SAMPLES["NIFTY"]]["LastPric"] = "3"
            with self.assertRaisesRegex(ValueError, "price reconciliation"):
                option_price_moves(*args, cutoff)

    def test_pricing_audit_preserves_wire_iv_and_partial_estimates(self):
        args = self.root / "index", self.root / "options", self.root
        with self.assertRaisesRegex(ValueError, "two verified"):
            option_pricing_inputs(*args)
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response):
            self.run_session(True)
        rows = {"NSE:" + symbol: dict(TckrSymb=name, FinInstrmId="1", StrkPric="2", OptnTp="CE",
                 FininstrmActlXpryDt="2026-03-10", NewBrdLotQty="10", OpnPric="1", HghPric="5",
                 LwPric="1", LastPric="2") for name, symbol in SAMPLES.items()}
        with patch("trading.option_daily._exchange_rows", return_value=rows):
            audit = option_pricing_inputs(*args)
            self.assertEqual(audit["model_status"], "INSUFFICIENT DATA")
            self.assertFalse(audit["entries_enabled"])
            for sample in audit["options"].values():
                self.assertEqual((sample["matched_minutes"], sample["complete_estimate_minutes"]), (375, 374))
                self.assertEqual(sample["estimate_null_counts"], dict(iv=0, delta=0, gamma=0, theta=0, vega=1))
            rows["NSE:" + SAMPLES["NIFTY"]]["OpnPric"] = "2"
            with self.assertRaisesRegex(ValueError, "price reconciliation"):
                option_pricing_inputs(*args)

    def test_future_reference_checks_prices_and_replays_without_refetch(self):
        args = self.root / "index", self.root / "options", self.root
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response):
            self.run_session(True)
        prices = dict(OpnPric="1", HghPric="5", LwPric="1", LastPric="2")
        call = "NSE:" + SAMPLES["BANKNIFTY"]
        symbol = "NSE:BANKNIFTY26MARFUT"
        rows = [[ts, 10, 15, 9, 10 + i % 4, i] for i, ts in enumerate(self.minutes)]
        future = dict(OpnPric="10", HghPric="15", LwPric="9", LastPric="12",
                      FinInstrmId="51701", FininstrmActlXpryDt="2026-03-30")
        payload = dict(s="ok", schema_version=1, symbol=symbol, resolution="1", candles=rows, columns=CORE)
        with patch("trading.option_daily._listed_future", return_value=(symbol, future)), \
                patch("trading.option_daily._exchange_rows", return_value={call: prices}), \
                patch("trading.expired_option.fetch_sdk_history", return_value=json.dumps(payload).encode()) as fetch:
            self.assertEqual(banknifty_future_prices(*args, capture=False)["status"], "missing capture")
            future["LastPric"] = "3"
            mismatch = banknifty_future_prices(*args, capture=True)
            with self.assertRaisesRegex(ValueError, "UTC offset"):
                banknifty_futures_premium(*args, datetime(2026, 3, 9, 12))
            with self.assertRaisesRegex(ValueError, "verified"):
                banknifty_futures_premium(*args, datetime.fromtimestamp(self.minutes[-1] + 60, timezone.utc))
            self.assertFalse(mismatch["reference_verified"])
            self.assertFalse(mismatch["nse_daily_price_matches"]["last"])
            self.assertNotIn("aligned_parquet", mismatch)
            future["LastPric"] = "12"
            full = banknifty_future_prices(*args, capture=True)
            self.assertEqual(full, banknifty_future_prices(*args, capture=False))
            fetch.assert_called_once_with(dict(symbol=symbol, resolution="1", range_from="2026-03-09",
                range_to="2026-03-09", date_format="1", include_greeks="0", include_oi="0"), method="fno_historical_data")
            table = pq.ParquetFile(full["aligned_parquet"]["path"]).read()
            self.assertTrue(full["reference_verified"])
            self.assertEqual(table["future_close"].to_pylist(), [r[4] for r in rows])
            self.assertEqual(table["available_at_utc"][0].value, (self.minutes[0] + 60) * 1000)
            self.assertEqual(table.schema.metadata[b"future_capture_id"].decode(), full["capture_id"])
        self.assertEqual(inspect_response(json.dumps(payload | {"candles": self.rows[1:]}).encode(),
                                         symbol, SESSION)["quality"], "partial")
        with self.assertRaisesRegex(ValueError, "optional fields"):
            inspect_response(json.dumps(payload | {"columns": CORE + ["delta"],
                             "candles": [self.rows[0] + [0]]}).encode(), symbol, SESSION)

    def test_future_listing_binds_symbol_and_expiry_before_capture(self):
        call = dict(FininstrmActlXpryDt="2026-03-30")
        name = "BANKNIFTY-history_underlying_symbols.json"
        raw = json.dumps(dict(data=dict(expiry_date="2026-03-30", contracts=dict(futures=[])))).encode()
        manifest = json.dumps(dict(fyers_responses={name: dict(sha256=digest(raw))})).encode()
        folder = self.root / digest(manifest)
        folder.mkdir()
        (folder / "manifest.json").write_bytes(manifest)
        (folder / name).write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "expiry-matched"):
            _listed_future(self.root, folder.name, call)
        (folder / name).write_bytes(raw + b" ")
        with self.assertRaisesRegex(ValueError, "checksum"):
            _listed_future(self.root, folder.name, call)

    def test_weekly_references_exclude_target_and_resume_after_denial(self):
        args = self.root / "index", self.root / "options", self.root
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response):
            self.run_session(True)
        expiry = "2026-03-10"
        prices = dict(OpnPric="1", HghPric="5", LwPric="1", LastPric="2", FininstrmActlXpryDt=expiry)
        rows = {"NSE:" + SAMPLES["NIFTY"]: prices}
        for leg, key in zip(("23950CE", "23950PE", "24050CE", "24050PE"), ("45468", "45472", "45475", "45476")):
            rows["NSE:NIFTY26310" + leg] = dict(prices, FinInstrmId=key, TckrSymb="NIFTY",
                                                StrkPric=leg[:-2], OptnTp=leg[-2:])
        listing = dict(expiry_date=expiry, contracts=dict(options=list(rows)))

        def core_response(params, **kwargs):
            return json.dumps(dict(s="ok", symbol=params["symbol"], schema_version=1, resolution="1",
                                   columns=CORE, candles=self.rows)).encode()

        with patch("trading.option_daily._exchange_rows", return_value=rows), \
                patch("trading.option_daily._expiry_listing", return_value=listing):
            with patch("trading.expired_option.fetch_sdk_history", return_value=b'{"s":"error","code":-16}') as fetch:
                result = nifty_weekly_reference_prices(*args, capture=True)
                fetch.assert_called_once()
                self.assertFalse(result["prices_verified"])
                self.assertNotIn("aligned_parquet", result)
            with patch("trading.expired_option.fetch_sdk_history", side_effect=core_response) as fetch:
                result = nifty_weekly_reference_prices(*args, capture=True)
                self.assertTrue(result["prices_verified"])
                self.assertEqual(fetch.call_count, 4)
                self.assertNotIn("NSE:" + SAMPLES["NIFTY"], result["contracts"])
                self.assertEqual(result, nifty_weekly_reference_prices(*args, capture=False))
                table = pq.ParquetFile(result["aligned_parquet"]["path"]).read()
                self.assertEqual(table.column_names, ["start_utc", "available_at_utc", "23950CE", "23950PE", "24050CE", "24050PE"])
                rows["NSE:NIFTY2631023950PE"]["LastPric"] = "3"
                failed = nifty_weekly_reference_prices(*args, capture=True)
                self.assertFalse(failed["prices_verified"])
                self.assertNotIn("aligned_parquet", failed)
                self.assertEqual(fetch.call_count, 4)
            for row in rows.values():
                row["ClsPric"] = "4"
            start = self.minutes[-1]
            bars = [[t, 2, 5, 1, 3, 1] for t in range(start, start + 60, 5)]
            def five_seconds(params, **kwargs):
                return json.dumps(dict(s="ok", symbol=params["symbol"], schema_version=1, resolution="5S",
                                       columns=CORE, candles=bars)).encode()
            with patch("trading.expired_option.fetch_sdk_history", side_effect=five_seconds) as fetch:
                result = nifty_closing_minute(*args, capture=True)
                self.assertTrue(result["comparison_complete"])
                self.assertFalse(result["prices_verified"])
                self.assertEqual(result, nifty_closing_minute(*args, capture=True))
                self.assertEqual(fetch.call_count, 4)
                leg = result["contracts"]["NSE:NIFTY2631023950PE"]
                self.assertEqual(leg["minute_ohlc_matches"], dict(open=False, high=True, low=True, close=False))
                self.assertEqual(float(leg["close_minus_nse_last"]), 0)
                self.assertFalse(leg["close_matches_nse_official_close"])

    def test_denial_stops_network_and_a_later_run_can_recover(self):
        with patch("trading.expired_option.fetch_sdk_history", return_value=b'{"s":"error","code":-16}') as fetch:
            denied = self.run_session(True)
            fetch.assert_called_once()
        self.assertEqual(denied["pairs"]["NIFTY"]["option_report"]["provider_code"], -16)
        self.assertEqual(denied["pairs"]["BANKNIFTY"]["status"], "missing capture")
        with patch("trading.expired_option.fetch_sdk_history", side_effect=self.response):
            self.assertTrue(self.run_session(True)["both_aligned"])
        self.assertTrue(self.run_session(False)["both_aligned"])
        first = denied["pairs"]["NIFTY"]["option_capture_id"]
        self.assertTrue((self.root / "options" / "listed" / LISTING_CAPTURE / "NIFTY" / first).is_dir())

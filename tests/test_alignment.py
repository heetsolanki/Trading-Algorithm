"""Test fixtures for a two-index, two-option historical session."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pyarrow.parquet as pq

from trading.alignment import LISTING_CAPTURE, SESSION, option_session
from trading.archive import save_capture
from trading.history import HistoryRequest
from trading.listings import SAMPLES
from trading.option_daily import option_price_moves, option_pricing_inputs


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

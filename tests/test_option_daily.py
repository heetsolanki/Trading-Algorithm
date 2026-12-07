import unittest
import json
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pyarrow as pa

from trading.alignment import LISTING_CAPTURE, SESSION
from trading.expired_option import CORE, inspect_response
from trading.history import HistoryError
from trading.listings import DAY, SAMPLES
from trading.option_daily import check_daily_source, compare_day, minute_evidence


class DailyComparisonTests(unittest.TestCase):
    def test_volume_residue_and_oi_cadence_exclude_missing_observations(self):
        starts = list(SESSION.minutes())[:9]
        table = pa.table(dict(start_utc=pa.array([v * 1000 for v in starts], type=pa.timestamp("ms", tz="UTC")),
                              option_volume=[65, 0, 132, 130, 65, 65, 65, 65, 65],
                              option_open_interest=[65, 130, 130, 130, 195, None, 260, 325, 325]))
        prior = dict(FinInstrmId="42", TckrSymb="NIFTY", FininstrmActlXpryDt="2026-03-10",
                     StrkPric="24000.00", OptnTp="CE", NewBrdLotQty="65", OpnIntrst="65")
        current = prior | dict(OpnIntrst="390", ChngInOpnIntrst="325", TtlNbOfTxsExctd="6", TtlTradgVol="10")
        observed = minute_evidence(table, current, prior)
        self.assertEqual(observed["volume_basis"], dict(fyers_minute_sum=652, nse_executed_trades=6,
                         nse_contracts=10, nse_contract_units=650, matches_trade_count=False,
                         matches_contract_count=False, matches_contract_units=False))
        self.assertEqual(observed["volume_non_lot_minutes"], [
            dict(start_ist="2026-03-09T09:17:00+05:30", quantity=132, remainder_units=2)])
        self.assertEqual(observed["oi_change_interval_minutes"], {3: 1})
        self.assertEqual(observed["observed_oi_changes"], 3)
        self.assertTrue(observed["first_oi_matches_prior"])
        self.assertEqual(observed["last_observed_oi_change_ist"], "2026-03-09T09:22:00+05:30")
        for change in [dict(FinInstrmId="other"), dict(OpnIntrst="64")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                minute_evidence(table, current, prior | change)

    def test_compare_last_trade_and_quantity_with_historical_lot(self):
        table = pa.table(dict(option_open=[Decimal("10"), Decimal("11")],
                              option_high=[Decimal("13"), Decimal("14")],
                              option_low=[Decimal("9"), Decimal("10")],
                              option_close=[Decimal("11"), Decimal("12")],
                              option_volume=[65, 130], option_open_interest=[260, 325]))
        row = dict(OpnPric="10", HghPric="14", LwPric="9", LastPric="12", ClsPric="12.5",
                   TtlTradgVol="3", NewBrdLotQty="65", OpnIntrst="325")
        self.assertTrue(compare_day(table, row)["all_match"])
        result = compare_day(table, row | dict(TtlTradgVol="4", OpnIntrst="260"))
        self.assertFalse(result["all_match"])
        self.assertFalse(result["fields"]["quantity"]["matches"])
        self.assertFalse(result["fields"]["open_interest"]["matches"])
        self.assertTrue(result["fields"]["last"]["matches"])
        self.assertEqual(result["fyers_minutes_at_nse_final_oi"], 1)
        null_final = table.set_column(5, "option_open_interest", pa.array([325, None]))
        self.assertIsNone(compare_day(null_final, row)["fields"]["open_interest"]["fyers"])

    def test_daily_capture_replay_and_three_source_disagreement(self):
        expected = {k: dict(fyers="12", nse="12") for k in ("open", "high", "low", "last", "quantity", "open_interest")}
        expected["quantity"] = dict(fyers="21", nse="20")
        minute = dict(option_capture_id="fixture", fields=expected, nse_official_close="11.5")
        baseline = dict(listing_capture_id=LISTING_CAPTURE, nse_sha256="nse-fixture", all_match=False,
                        options={"NSE:" + s: minute for s in SAMPLES.values()})

        def respond(params, *, method):
            self.assertEqual((params["resolution"], params["include_oi"], params["include_greeks"]),
                             ("1D", "1", "0"))
            self.assertEqual((method, params["range_from"], params["range_to"]), ("fno_historical_data", DAY, DAY))
            return json.dumps(dict(s="ok", schema_version=1, symbol=params["symbol"], resolution="1D",
                              columns=CORE + ["open_interest"],
                              candles=[[SESSION.minutes()[0], 12, 12, 11, 11.5, 20, 12]])).encode()

        with tempfile.TemporaryDirectory() as temp, patch("trading.option_daily.reconcile_day", return_value=baseline), \
                patch("trading.expired_option.fetch_sdk_history", side_effect=respond) as fetch:
            root = Path(temp)
            self.assertFalse(check_daily_source(root, root, root, capture=False)["both_daily_observed"])
            result = check_daily_source(root, root, root, capture=True)
            self.assertEqual(result, check_daily_source(root, root, root, capture=False))
            self.assertEqual(fetch.call_count, 2)
            self.assertTrue(result["both_daily_observed"])
            self.assertFalse(result["comparable_fields_agree"])
            for option in result["options"].values():
                self.assertTrue(option["fields"]["quantity"]["daily_matches_nse"])
                self.assertFalse(option["fields"]["quantity"]["daily_matches_minutes"])
                self.assertTrue(option["close"]["matches_nse_official_close"])
                self.assertFalse(option["close"]["matches_nse_last"])

    def test_daily_rejects_wrong_day_duplicate_rows_and_handles_null_oi(self):
        symbol = "NSE:" + SAMPLES["NIFTY"]
        payload = dict(s="ok", symbol=symbol, resolution="1D", schema_version=1, columns=CORE + ["open_interest"])
        row = [SESSION.minutes()[0], 10, 10, 10, 10, 1, None]
        for rows in ([row, row], [[row[0] - 86400, *row[1:]]], [[*row[:5], True, 12]]):
            with self.subTest(rows=rows), self.assertRaises(HistoryError):
                inspect_response(json.dumps(payload | dict(candles=rows)).encode(), symbol, SESSION, "1D")
        report = inspect_response(json.dumps(payload | dict(candles=[row])).encode(), symbol, SESSION, "1D")
        self.assertEqual((report["quality"], report["open_interest"]), ("partial", None))

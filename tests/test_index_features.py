import unittest
from datetime import datetime, timedelta
from decimal import localcontext

from trading.archive import json_digest
from trading.index_features import index_realized_volatility, index_relationships, index_returns
from trading.index_outcomes import index_research_rows, realized_index_returns


def timeline(events):
    return dict(events=events, source="FYERS", sessions=[], bar_minutes=1,
                as_of_utc="2026-03-09T10:00:00+00:00", availability="modeled candle close",
                events_sha256=json_digest(events))


def event(day, minute, price, symbol="NSE:NIFTY50-INDEX"):
    start = datetime.fromisoformat(f"2026-03-{day}T03:45:00+00:00") + timedelta(minutes=minute)
    return dict(symbol=symbol, start_utc=start.isoformat(), available_at_utc=(start + timedelta(minutes=1)).isoformat(),
                close=price)


class IndexReturnTests(unittest.TestCase):
    def test_intraday_volatility_uses_session_open_and_resets(self):
        bars = [event("06", 0, "2") | {"open": "1"}, event("06", 1, "1") | {"open": "1.5"},
                event("09", 0, "500") | {"open": "500"}]
        result = index_realized_volatility(timeline(bars))
        first, second = result["rows"]
        self.assertEqual((first["observations"], first["realized_variance"], first["realized_volatility"]),
                         (2, "0.960906027836", "0.980258143469"))
        self.assertEqual((second["observations"], second["realized_volatility"]), (1, "0.000000000000"))
        self.assertEqual(index_realized_volatility(timeline([]))["rows"], [])
        with self.assertRaisesRegex(ValueError, "adjacent"):
            index_realized_volatility(timeline([bars[0], event("06", 2, "10")]))

    def test_research_inputs_are_frozen_at_anchor_even_if_future_close_changes(self):
        bars = []
        for i, close in enumerate(("10", "15", "12", "18")):
            bars.extend([event("06", i, close), event("06", i, "100", "NSE:NIFTYBANK-INDEX")])
        self.assertEqual(index_research_rows(timeline(bars[:-2]), 2, 1)["row_count"], 0)
        full = index_research_rows(timeline(bars), 2, 1)
        self.assertEqual((full["matured_outcomes"], full["excluded_warmup"], full["row_count"]), (6, 4, 2))
        first = full["rows"][0]
        self.assertEqual(first["features"]["simple_return"], "-0.200000000000")
        self.assertIsNone(first["features"]["pearson_correlation"])
        self.assertEqual(first["realized_return"], "0.500000000000")
        self.assertEqual(first["anchor_available_at_utc"], bars[-4]["available_at_utc"])
        self.assertEqual(first["outcome_available_at_utc"], bars[-2]["available_at_utc"])
        bars[-2]["close"] = "24"
        changed = index_research_rows(timeline(bars), 2, 1)["rows"][0]
        self.assertEqual(first["features"], changed["features"])
        self.assertEqual(changed["realized_return"], "1.000000000000")

    def test_decimal_precision_and_session_resets(self):
        events = [event("06", 0, "3"), event("06", 0, "10", "NSE:NIFTYBANK-INDEX"),
                  event("06", 1, "4"), event("06", 1, "9", "NSE:NIFTYBANK-INDEX"),
                  event("06", 2, "4"), event("09", 0, "100")]
        with localcontext() as ctx:
            ctx.prec = 3
            result = index_returns(timeline(events))
        self.assertEqual([r["simple_return"] for r in result["rows"]],
                         [None, None, "0.333333333333", "-0.100000000000", "0.000000000000", None])
        self.assertEqual(index_returns(timeline(events[:4]))["rows"], result["rows"][:4])
        self.assertEqual(index_returns(timeline([]))["row_count"], 0)

    def test_gap_is_not_a_one_bar_return(self):
        with self.assertRaisesRegex(ValueError, "adjacent"):
            index_returns(timeline([event("06", 0, "1"), event("06", 2, "2")]))

    def test_realized_outcomes_publish_only_at_maturity_and_reset_at_the_open(self):
        candles = [event("06", i, str(n)) for i, n in enumerate([4, 5, 6, 4])]
        candles += [event("09", 0, "20"), event("09", 1, "10")]
        actual = realized_index_returns(timeline(candles), 2)["rows"]
        self.assertEqual([r["realized_return"] for r in actual], ["0.500000000000", "-0.200000000000"])
        self.assertEqual(actual[0]["anchor_available_at_utc"], candles[0]["available_at_utc"])
        self.assertEqual(actual[0]["outcome_available_at_utc"], candles[2]["available_at_utc"])
        self.assertEqual(realized_index_returns(timeline(candles[:2]), 2)["rows"], [])
        self.assertEqual(realized_index_returns(timeline(candles[:3]), 2)["rows"], actual[:1])
        for value in (0, -1, 181, 4):
            with self.subTest(horizon=value), self.assertRaisesRegex(ValueError, "whole replay bars"):
                realized_index_returns(timeline([]) | dict(bar_minutes=3), value)
        with self.assertRaisesRegex(ValueError, "consecutive"):
            realized_index_returns(timeline([candles[0], candles[2]]), 2)

    def test_aligned_windows_and_zero_variance(self):
        events = []
        for minute, (n, b) in enumerate((("10", "100"), ("11", "100"), ("11", "100"), ("12", "98"))):
            events.extend([event("06", minute, n), event("06", minute, b, "NSE:NIFTYBANK-INDEX")])
        events.extend([event("09", 0, "20"), event("09", 0, "90", "NSE:NIFTYBANK-INDEX")])
        returns = index_returns(timeline(events))
        rows = index_relationships(returns, 2)["rows"]
        self.assertEqual([r["window_observations"] for r in rows], [0, 1, 2, 2, 0])
        self.assertEqual(rows[1]["bank_minus_nifty_return"], "-0.100000000000")
        self.assertIsNone(rows[1]["nifty_return_sd"])
        self.assertEqual(rows[2]["banknifty_return_sd"], "0.000000000000")
        self.assertIsNone(rows[2]["pearson_correlation"])
        self.assertEqual(rows[3]["pearson_correlation"], "-1.000000000000")
        self.assertIsNone(rows[4]["bank_minus_nifty_return"])
        with self.assertRaisesRegex(ValueError, "at least two"):
            index_relationships(returns, 1)
        returns["rows"].pop()
        with self.assertRaisesRegex(ValueError, "aligned bar"):
            index_relationships(returns, 2)

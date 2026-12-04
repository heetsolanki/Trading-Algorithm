import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from trading.__main__ import main
from trading.archive import save_capture
from trading.history import IST, SYMBOLS, HistoryRequest
from trading.replay import replay_index_prices


DAY = date(2026, 3, 9)
OPEN = datetime(2026, 3, 9, 9, 15, tzinfo=IST)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.rows = [[int(OPEN.timestamp()) + i * 60, 10.12345678, 15, 9, 11, 123] for i in range(375)]

    def capture(self, name, rows, root=None):
        raw = json.dumps(dict(s="ok", candles=rows)).encode()
        return save_capture(root or self.root, HistoryRequest(name, DAY), raw)

    def test_as_of_boundaries_order_decimal_and_sources(self):
        ids = {symbol: self.capture(name, self.rows)["capture_id"] for name, symbol in SYMBOLS.items()}
        before = OPEN + timedelta(seconds=60, microseconds=-1)
        self.assertEqual(replay_index_prices(self.root, DAY, before)["events"], [])
        close = OPEN + timedelta(minutes=1)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = main(["--archive", str(self.root), "replay-index-prices", DAY.isoformat(),
                       "--as-of", close.isoformat()])
        self.assertEqual(rc, 0)
        first = json.loads(out.getvalue())
        self.assertEqual(first, replay_index_prices(self.root, DAY, close.astimezone(timezone.utc)))
        self.assertFalse(first["entries_enabled"])
        self.assertEqual({s: v["capture_id"] for s, v in first["captures"].items()}, ids)
        self.assertEqual([e["symbol"] for e in first["events"]], sorted(SYMBOLS.values()))
        for event in first["events"]:
            self.assertEqual(set(event), {"symbol", "start_utc", "available_at_utc", "open", "high", "low", "close"})
            self.assertEqual(event["open"], "10.12345678")
            self.assertEqual(datetime.fromisoformat(event["available_at_utc"]), close)
        self.capture("NIFTY", self.rows)
        full = replay_index_prices(self.root, DAY, OPEN + timedelta(minutes=375))
        self.assertEqual(full["event_count"], 750)
        self.assertEqual(full["events"][:2], first["events"])
        keys = [(e["available_at_utc"], e["symbol"]) for e in full["events"]]
        self.assertEqual(keys, sorted(set(keys)))

    def test_future_price_change_does_not_change_already_visible_events(self):
        other = self.root / "different"
        # Keep independent versions in disjoint archive roots.
        original = self.root / "original"
        changed = [*self.rows[:-1], [*self.rows[-1][:4], 14, 123]]
        for name in SYMBOLS:
            self.capture(name, self.rows, original)
            self.capture(name, changed, other)
        cutoff = OPEN + timedelta(minutes=374, seconds=59, microseconds=999999)
        left = replay_index_prices(original, DAY, cutoff)
        right = replay_index_prices(other, DAY, cutoff)
        self.assertEqual(left["events"], right["events"])
        self.assertNotEqual(left["captures"], right["captures"])

    def test_missing_conflicting_capture_and_naive_time_fail_closed(self):
        self.capture("NIFTY", self.rows)
        with self.assertRaisesRegex(ValueError, "both indices"):
            replay_index_prices(self.root, DAY, OPEN)
        self.capture("BANKNIFTY", self.rows)
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            replay_index_prices(self.root, DAY, OPEN.replace(tzinfo=None))
        self.capture("NIFTY", [*self.rows[:-1], [*self.rows[-1][:4], 14, 123]])
        with self.assertRaisesRegex(ValueError, "conflict-free"):
            replay_index_prices(self.root, DAY, OPEN)

    def test_corrupt_parquet_in_otherwise_complete_session_fails(self):
        self.capture("NIFTY", self.rows)
        bank = self.capture("BANKNIFTY", self.rows)
        (self.root / bank["capture_id"] / "candles.parquet").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "intact archive"):
            replay_index_prices(self.root, DAY, OPEN)

    def test_resampling_respects_session_open_ohlc_and_partial_windows(self):
        rows = [[row[0], i+2, i+5, i+1, i+4, 0] for i, row in enumerate(self.rows)]
        for name in SYMBOLS:
            self.capture(name, rows)
        for width in (3, 5, 15, 30):
            with self.subTest(width=width):
                first_close = OPEN + timedelta(minutes=width)
                before = replay_index_prices(self.root, DAY, first_close - timedelta(microseconds=1), width)
                self.assertEqual(before["event_count"], 0)
                events = replay_index_prices(self.root, DAY, first_close, width)["events"]
                self.assertEqual(len(events), 2)
                for event in events:
                    self.assertEqual(datetime.fromisoformat(event["start_utc"]), OPEN)
                    self.assertEqual(datetime.fromisoformat(event["available_at_utc"]), first_close)
                    values = [event[key] for key in ("open", "high", "low", "close")]
                    self.assertEqual(values, [f"{i}.00000000" for i in (2, width+4, 1, width+3)])
                full = replay_index_prices(self.root, DAY, OPEN + timedelta(days=1), width)
                self.assertEqual(full["event_count"], 2 * (375 // width))

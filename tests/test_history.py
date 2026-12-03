"""Protocol fixtures only. All captures in this suite live in temporary directories."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, asdict
from datetime import date, datetime
from decimal import Decimal
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pyarrow.parquet as pq

from trading.__main__ import main
from trading.archive import coverage, save_capture
from trading.history import HISTORY_URL, IST, HistoryError, HistoryRequest, decode_history, fetch_history
from trading.policy import APPROVED_POLICY


QUERY = HistoryRequest("NIFTY", date(2023, 8, 2))
# FYERS historical-data documentation example. Used only for parser contract tests.
ROW = [1690934400, 609.85, 610.5, 594.1, 598.45, 14977497]


def body(*rows):
    return json.dumps({"s": "ok", "candles": rows}).encode()


class ValidationTests(unittest.TestCase):
    def test_request_scope(self):
        self.assertEqual(HistoryRequest("BANKNIFTY", QUERY.day).parameters()["symbol"],
                         "NSE:NIFTYBANK-INDEX")
        for symbol, day in [("SBIN", QUERY.day), ("NIFTY", datetime.now(IST).date())]:
            with self.subTest(symbol=symbol, day=day), self.assertRaises(HistoryError):
                HistoryRequest(symbol, day)

    def test_reject_entire_malformed_response(self):
        invalid = [b'null', b'{', b'{"s":"ok","s":"error","candles":[]}',
                   b'{"s":"error","candles":[]}', b'{"s":"ok","code":400,"candles":[]}',
                   body([0]), body(ROW, ROW), body([ROW[0] + 60, *ROW[1:]], ROW)]
        for index, value in [(0, True), (0, ROW[0] + 1), (0, ROW[0] + 86400),
                             (1, None), (1, 0), (1, "609"), (2, 1), (3, float("nan")),
                             (4, float("inf")), (4, 1.234567891), (5, -1), (5, True),
                             (5, 2**63)]:
            row = ROW.copy()
            row[index] = value
            invalid.append(body(row))
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(HistoryError):
                decode_history(payload, QUERY)

    def test_gap_keeps_original_observations(self):
        later = [ROW[0] + 180, *ROW[1:]]
        table, gaps = decode_history(body(ROW, later), QUERY)
        self.assertEqual(table.num_rows, 2)
        self.assertEqual(gaps, [[ROW[0] + 60, later[0]]])
        self.assertEqual(table["open"][0].as_py(), Decimal("609.85"))

    def test_approved_limits(self):
        self.assertEqual(asdict(APPROVED_POLICY), dict(starting_capital_inr=50000,
            planned_trade_risk_inr=500, daily_loss_limit_inr=1000, baseline_drawdown_limit_inr=5000,
            aggregate_open_risk_limit_inr=1000, max_open_positions=1, max_completed_trades_per_day=3,
            initial_min_net_reward_per_risk=2, overnight_permitted=False,
            permitted_entries=("BUY CE", "BUY PE")))
        with self.assertRaises(FrozenInstanceError):
            APPROVED_POLICY.max_open_positions = 2


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "archive"

    def capture(self, payload):
        return save_capture(self.root, QUERY, payload)

    def test_parallel_retries_preserve_receipts_and_count_once(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(self.capture, [body(ROW)] * 3))
        self.assertEqual(len({r["capture_id"] for r in results}), 3)
        session, = coverage(self.root)["sessions"]
        self.assertEqual((session["quality"], session["rows"]), ("observed", 1))
        self.assertEqual(len(session["capture_ids"]), 3)
        capture = self.root / results[0]["capture_id"]
        self.assertEqual((capture / "response.bin").read_bytes(), body(ROW))
        table = pq.ParquetFile(capture / "candles.parquet").read()
        self.assertEqual(table["volume"].to_pylist(), [ROW[-1]])
        self.assertEqual(table.schema.metadata[b"raw_sha256"].decode(), results[0]["raw_sha256"])

    def test_conflict_on_changed_retrieval(self):
        self.capture(body(ROW))
        self.capture(body([*ROW[:-1], 0]))
        session, = coverage(self.root)["sessions"]
        self.assertEqual(session["quality"], "conflict")
        self.assertNotIn("rows", session)

    def test_empty_after_observations_requires_review(self):
        self.capture(body(ROW))
        self.capture(body())
        self.assertEqual(coverage(self.root)["sessions"][0]["quality"], "conflict")

    def test_partial_write_remains_inspectable(self):
        with patch("trading.archive.pq.write_table", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.capture(body(ROW))
        audit = coverage(self.root)
        self.assertEqual(audit["sessions"], [])
        self.assertEqual(audit["archive_issues"][0]["issue"], "incomplete capture")
        stage, = self.root.iterdir()
        self.assertEqual((stage / "response.bin").read_bytes(), body(ROW))

    def test_tampered_files_excluded(self):
        for name in ("response.bin", "request.json", "manifest.json", "candles.parquet"):
            receipt = self.capture(body(ROW))
            (self.root / receipt["capture_id"] / name).write_bytes(b"changed")
        audit = coverage(self.root)
        self.assertEqual(audit["sessions"], [])
        self.assertEqual(len(audit["archive_issues"]), 4)

    def test_quarantine_and_empty_response(self):
        for payload, expected in [(b"malformed", "rejected"), (body(), "empty")]:
            receipt = self.capture(payload)
            path = self.root / receipt["capture_id"]
            self.assertEqual(receipt["quality"], expected)
            self.assertEqual((path / "response.bin").read_bytes(), payload)
            self.assertFalse((path / "candles.parquet").exists())
        self.assertEqual(coverage(self.root)["sessions"][0]["quality"], "review required")

    def test_cli_request_through_coverage(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = body(ROW)
        creds = {"FYERS_APP_ID": "fixture-id", "FYERS_ACCESS_TOKEN": "fixture-secret"}
        out = io.StringIO()
        with patch.dict(os.environ, creds), patch("trading.history.build_opener") as builder:
            builder.return_value.open.return_value = response
            with contextlib.redirect_stdout(out):
                rc = main(["--archive", str(self.root), "fetch-history", "NIFTY", "2023-08-02"])
            req = builder.return_value.open.call_args.args[0]
            redirect = builder.call_args.args[0]
            self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "https://invalid"))
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out.getvalue())["minute_check"]["status"], "calendar_unknown")
        self.assertEqual(req.full_url.split("?")[0], HISTORY_URL)
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(parse_qs(urlsplit(req.full_url).query),
                         {k: [v] for k, v in QUERY.parameters().items()})
        self.assertNotIn("fixture-secret", out.getvalue())
        with contextlib.redirect_stdout(status := io.StringIO()):
            self.assertEqual(main(["--archive", str(self.root), "status"]), 1)
        self.assertFalse(json.loads(status.getvalue())["entries_enabled"])

    def test_missing_credentials_and_provider_failures(self):
        with patch.dict(os.environ, {}, clear=True), patch("trading.history.build_opener") as builder:
            with self.assertRaisesRegex(HistoryError, "required"):
                fetch_history(QUERY)
            builder.assert_not_called()
        errors = [HTTPError(HISTORY_URL, 429, "sensitive detail", {}, None),
                  URLError("sensitive detail"), TimeoutError("sensitive detail")]
        with patch.dict(os.environ, {"FYERS_APP_ID": "id", "FYERS_ACCESS_TOKEN": "token"}):
            for error in errors:
                with patch("trading.history.build_opener") as builder:
                    builder.return_value.open.side_effect = error
                    with self.assertRaises(HistoryError) as caught:
                        fetch_history(QUERY)
                    self.assertNotIn("sensitive detail", str(caught.exception))
                    builder.return_value.open.assert_called_once()
        self.assertFalse(self.root.exists())

    def test_history_denial_reports_only_safe_diagnostics(self):
        for status, raw, expected in [
            (403, b'{"s":"error","code":-403,"message":"private detail"}', "Market Data"),
            (401, b'{"s":"error","code":-16,"message":"private detail"}', "Sign in again"),
            (403, b'<html>private detail</html>', "without a recognized FYERS error code"),
            (403, b'{"s":"error","code":"private detail"}', "without a recognized FYERS error code"),
        ]:
            stream = io.BytesIO(raw)
            with self.subTest(status=status, expected=expected), patch.dict(os.environ, {
                "FYERS_APP_ID": "fixture-id", "FYERS_ACCESS_TOKEN": "fixture-token",
            }), patch("trading.history.build_opener") as builder:
                builder.return_value.open.side_effect = HTTPError(HISTORY_URL, status, "", {}, stream)
                with contextlib.redirect_stderr(out := io.StringIO()):
                    self.assertEqual(main(["--archive", str(self.root), "fetch-history",
                                           "NIFTY", "2026-03-09"]), 2)
                self.assertIn(expected, out.getvalue())
                self.assertNotIn("private detail", out.getvalue())
                self.assertTrue(stream.closed)
                builder.return_value.open.assert_called_once()
                self.assertFalse(self.root.exists())

    def test_opaque_403_support_evidence_is_allowlisted(self):
        from trading.history import _http_failure
        for media, raw, ray, expected in [
            ("text/plain; private detail", b"private detail", "0123456789abcdef-BLR",
             ["media=text/plain", "body=unrecognized", "CF-Ray=0123456789abcdef-BLR"]),
            ("text/html", b"<html>private detail", "private detail", ["body=HTML"]),
            ("private detail", b"", "", ["media=other/unspecified", "body=empty"]),
            ("application/json", b'{"detail":"private detail"}', "", ["body=JSON object"]),
            ("text/plain", b"x" * 9000, "", ["body=exceeds diagnostic limit"]),
        ]:
            with self.subTest(expected=expected):
                headers = Message()
                headers["content-type"] = media
                headers["cf-ray"] = ray
                headers["Set-Cookie"] = "private detail"
                if media == "text/html":
                    headers["cf-mitigated"] = "challenge"
                with HTTPError(HISTORY_URL, 403, "private detail", headers, io.BytesIO(raw)) as error:
                    line = _http_failure(error)
                for item in expected:
                    self.assertIn(item, line)
                self.assertIn("UTC=", line)
                self.assertEqual("challenge indicated" in line, media == "text/html")
                self.assertNotIn("private detail", line)

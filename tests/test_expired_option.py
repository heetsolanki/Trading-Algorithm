"""Offline protocol tests. All option captures here use isolated test directories."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pyarrow as pa
import pyarrow.parquet as pq
from requests import Response
from urllib3.response import HTTPResponse

from trading.__main__ import main
from trading.archive import digest
from trading.expired_option import CORE, ENDPOINT, SESSION, SYMBOL, inspect_response, parameters
from trading.history import HistoryError


def example(starts):
    return dict(s="ok", resolution="1", schema_version=1, symbol=SYMBOL,
                columns=[*CORE, "theta", "delta", "iv", "open_interest", "gamma", "vega"],
                candles=[[epoch, 12, 14, 10, 13, 0, -0.1, 0.5, 15, 0, 0, 1] for epoch in starts])


class ExpiredOptionTests(unittest.TestCase):
    def test_five_second_capture_is_limited_to_the_final_minute(self):
        start = SESSION.minutes()[-1]
        rows = [[t, 11, 14, 9, 13, 1] for t in range(start, start + 60, 5)]
        payload = dict(s="ok", resolution="5S", schema_version=1, symbol=SYMBOL, columns=CORE, candles=rows)

        def inspect(values):
            return inspect_response(json.dumps(payload | {"candles": values}).encode(), SYMBOL, SESSION, "5S")

        self.assertEqual(parameters(SYMBOL, SESSION.day, "5S", session=SESSION),
                         dict(symbol=SYMBOL, resolution="5S", range_from=str(start), range_to=str(start + 59),
                              date_format="0", include_greeks="0", include_oi="0"))
        self.assertEqual(inspect(rows)["quality"], "observed")
        self.assertEqual(inspect(rows[:-1]), dict(rows=11, missing_epoch=[start + 55], quality="partial"))
        self.assertEqual(inspect([])["quality"], "empty")
        for bad in ([rows[0], rows[0]], [[start - 5, *rows[0][1:]]], [[start + 1, *rows[0][1:]]],
                    [*rows, rows[-1]], [[start, 15, 14, 9, 13, 1]]):
            with self.subTest(bad=bad), self.assertRaises(HistoryError):
                inspect(bad)

    def test_sdk_capture_and_offline_replay(self):
        payload = example(SESSION.minutes())
        payload["greeks_at"] = "candle_close"
        payload["candles"][0][8] = None
        raw = json.dumps(payload, indent=1).encode()
        response = Response()
        response.status_code = 200
        response.raw = HTTPResponse(body=io.BytesIO(raw), preload_content=False)
        with tempfile.TemporaryDirectory() as temp:
            args = ["--option-archive", temp]
            with patch.dict(os.environ, {"FYERS_APP_ID": "fixture", "FYERS_ACCESS_TOKEN": "fixture"}), \
                    patch("requests.adapters.HTTPAdapter.send", return_value=response) as send, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main([*args, "probe-expired-option"]), 0)
                send.assert_called_once()
            request, = send.call_args.args
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.split("?")[0], ENDPOINT)
            self.assertEqual(parse_qs(urlsplit(request.url).query), {k: [v] for k, v in parameters().items()})
            receipt = json.loads(out.getvalue())
            report = receipt["report"]
            self.assertEqual((report["rows"], report["minute_check"]["status"]), (375, "complete"))
            self.assertEqual(report["null_counts"]["iv"], 1)
            self.assertEqual(report["null_counts"]["gamma"], 0)
            capture_id = receipt["capture_id"]
            path = Path(temp) / capture_id / "response.bin"
            self.assertEqual(path.read_bytes(), raw)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main([*args, "verify-expired-option", capture_id]), 0)
                self.assertEqual(json.loads(out.getvalue()), receipt)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main([*args, "project-expired-option", capture_id]), 0)
                projected = json.loads(out.getvalue())
            parquet = Path(projected["path"])
            stored = pq.ParquetFile(parquet).read()
            self.assertEqual(stored["iv"].null_count, 1)
            self.assertEqual(stored["theta"][0].as_py().to_eng_string(), "-0.1000000000000000")
            self.assertEqual((stored["available_at_utc"][0].value - stored["start_utc"][0].value), 60000)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main([*args, "project-expired-option", capture_id]), 0)
                self.assertEqual(json.loads(out.getvalue()), projected)
            # A valid container and updated file hash must still fail raw reconciliation.
            changed = stored.set_column(stored.schema.get_field_index("volume"), "volume",
                                        pa.array([1] * stored.num_rows, type=pa.int64()))
            pq.write_table(changed, parquet)
            parquet.with_name("sha256.txt").write_bytes(digest(parquet.read_bytes()).encode("ascii"))
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main([*args, "project-expired-option", capture_id]), 2)
                self.assertIn("disagree", err.getvalue())
            path.write_bytes(raw + b" ")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([*args, "verify-expired-option", capture_id]), 2)

    def test_empty_partial_and_missing_fields(self):
        start = SESSION.minutes()[0]
        payload = example([start + 60])
        payload["candles"][0].pop()
        payload["columns"].pop()
        report = inspect_response(json.dumps(payload).encode())
        self.assertEqual(report["quality"], "partial")
        self.assertEqual(report["missing_columns"], ["vega"])
        self.assertEqual(report["minute_check"]["missing_epoch"][0], [start, start + 60])
        payload = example(SESSION.minutes())
        for row in payload["candles"]:
            row[9] = None
        report = inspect_response(json.dumps(payload).encode())
        self.assertEqual((report["quality"], report["null_counts"]["open_interest"]), ("partial", 375))
        payload.update(s="no_data", candles=[])
        self.assertEqual(inspect_response(json.dumps(payload).encode())["quality"], "empty")

    def test_reject_mismatches_duplicates_and_bad_values(self):
        start = SESSION.minutes()[0]
        for change in [dict(symbol="NSE:OTHER"), dict(resolution="60"), dict(schema_version=True),
                       dict(columns=[*CORE, "iv", "implied_volatility"]),
                       dict(candles=example([start, start])["candles"]), dict(s="no_data")]:
            with self.subTest(change=change), self.assertRaises(HistoryError):
                inspect_response(json.dumps(example([start]) | change).encode())
        for index, value in [(0, start + 1), (0, start - 86400), (2, 1), (5, -1), (9, 1.5), (6, "bad")]:
            payload = example([start])
            payload["candles"][0][index] = value
            with self.subTest(index=index), self.assertRaises(HistoryError):
                inspect_response(json.dumps(payload).encode())
        with self.assertRaises(HistoryError):
            inspect_response(b'{"s":"ok","s":"error"}')

    def test_errors_do_not_echo_provider_detail(self):
        report = inspect_response(b'{"s":"error","code":-403,"message":"private detail"}')
        self.assertEqual(report, {"quality": "provider_error", "provider_code": -403})
        with patch.dict(os.environ, {}, clear=True), patch("requests.adapters.HTTPAdapter.send") as send, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["probe-expired-option"]), 2)
            self.assertIn("FYERS_APP_ID and FYERS_ACCESS_TOKEN", err.getvalue())
            send.assert_not_called()

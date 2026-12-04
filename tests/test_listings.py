import contextlib
import csv
import gzip
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pyarrow.parquet as pq
from requests import Response
from urllib3.response import HTTPResponse

from trading.__main__ import main
from trading.archive import digest
from trading.listings import BHAV, DAY, MASTER, SAMPLES, exchange_inventory, inspect_discovery


def seconds(day):
    return (date.fromisoformat(day) - date(1980, 1, 1)).days * 86400


def examples():
    master, daily = [], []
    for key, (name, symbol) in enumerate(SAMPLES.items(), 1):
        expiry, lot, strike = ("2026-03-10", "65", 24000) if name == "NIFTY" else ("2026-03-30", "30", 56000)
        common = dict(FinInstrmId=str(key), TckrSymb=name, NewBrdLotQty=lot, OptnTp="CE")
        master.append(dict(common, FinInstrmNm="OPTIDX", StockNm=symbol, MinLot=lot,
                           StartDt=seconds(DAY), XpryDt=seconds(expiry), StrkPric=strike * 100))
        daily.append(dict(common, TradDt=DAY, BizDt=DAY, Src="NSE", Sgmt="FO", FinInstrmTp="IDO",
                          FinInstrmNm=symbol, FininstrmActlXpryDt=expiry, StrkPric=strike,
                          TtlTradgVol="2", TtlNbOfTxsExctd="1"))
    return master, daily


def csv_bytes(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


class ListingTests(unittest.TestCase):
    def test_daily_membership_and_identity(self):
        master, daily = examples()
        master.append(dict(master[0], FinInstrmId="extra", StartDt=seconds("2026-03-10")))
        inventory = exchange_inventory(master, daily)
        self.assertEqual(len(inventory["NIFTY"]), 1)
        for change in [dict(MinLot="64"), dict(StartDt=seconds("2026-03-10")), dict(StrkPric=1),
                       dict(XpryDt=seconds("2026-03-11")), dict(StockNm="NIFTYOTHERCE")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                exchange_inventory([master[0] | change, *master[1:]], daily)
        for change in [dict(TradDt="2026-03-10"), dict(OptnTp="PE"), dict(TtlNbOfTxsExctd="0")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                exchange_inventory(master, [daily[0] | change, daily[1]])
        with self.assertRaises(ValueError):
            exchange_inventory(master, [*daily, daily[0]])

    def test_invalid_discovery_data(self):
        expiry = "2026-03-10"
        data = dict(symbol="NIFTY", from_date=DAY, to_date=expiry, expiry_dates=dict(options=[expiry]))
        for change in [dict(symbol="BANKNIFTY"), dict(from_date=expiry),
                       dict(expiry_dates=dict(options=[expiry, expiry])),
                       dict(expiry_dates=dict(options=["private value"]))]:
            with self.subTest(change=change), self.assertRaises(ValueError) as error:
                inspect_discovery(json.dumps(dict(s="ok", code=200, data=data | change)).encode(),
                                  "NIFTY", "expiry_dates", expiry, {})
            self.assertNotIn("private value", str(error.exception))

    def test_sdk_capture_then_offline_reproduction_and_tamper(self):
        master, daily = examples()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / MASTER).write_bytes(gzip.compress(csv_bytes(master)))
            with zipfile.ZipFile(root / BHAV, "w") as archive:
                archive.writestr(BHAV.removesuffix(".zip"), csv_bytes(daily))
            hashes = {f: digest((root / f).read_bytes()) for f in (MASTER, BHAV)}
            args = ["--listing-archive", temp]

            def respond(request, **kwargs):
                url = urlsplit(request.url)
                query = parse_qs(url.query)
                name = "BANKNIFTY" if "BANK" in query["symbol"][0] else "NIFTY"
                expiry = daily[int(name == "BANKNIFTY")]["FininstrmActlXpryDt"]
                self.assertEqual((request.method, url.hostname), ("GET", "api-t1.fyers.in"))
                if url.path.endswith("/expiry-dates"):
                    self.assertEqual(query["range_to"], [expiry])
                    data = dict(symbol=name, from_date=DAY, to_date=expiry, expiry_dates=dict(options=[expiry]))
                else:
                    self.assertTrue(url.path.endswith("/underlying-symbols"))
                    self.assertEqual(query["expiry_date"], [expiry])
                    data = dict(symbol=name, expiry_date=expiry, contracts=dict(options=["NSE:" + SAMPLES[name]]))
                result = Response()
                result.status_code = 200
                body = json.dumps(dict(s="ok", code=200, data=data)).encode()
                result.raw = HTTPResponse(body=io.BytesIO(body), preload_content=False)
                return result

            with patch("trading.listings.NSE_HASHES", hashes), patch.dict(os.environ, {
                "FYERS_APP_ID": "fixture", "FYERS_ACCESS_TOKEN": "fixture",
            }), patch("requests.adapters.HTTPAdapter.send", side_effect=respond) as send:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main([*args, "project-nse-listings"]), 0)
                    table = pq.read_table(json.loads(out.getvalue())["path"])
                    self.assertEqual(table.num_rows, 2)
                    self.assertEqual(table.schema.metadata[b"evidence_timing"], b"end_of_day")
                    self.assertEqual(table.schema.metadata[b"source"], b"NSE")
                    self.assertEqual(table["lot_size"].to_pylist(), [30, 65])
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main([*args, "capture-listed-options"]), 0)
                    receipt = json.loads(out.getvalue())
                capture_id = receipt["capture_id"]
                self.assertEqual(receipt["report"]["BANKNIFTY"]["shared"], 1)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main([*args, "verify-listed-options", capture_id]), 0)
                    self.assertEqual(json.loads(out.getvalue()), receipt)
                path = root / capture_id / "NIFTY-expiry_dates.json"
                path.write_bytes(path.read_bytes() + b" ")
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main([*args, "verify-listed-options", capture_id]), 2)
                    (root / MASTER).write_bytes(b"changed")
                    self.assertEqual(main([*args, "verify-nse-listings"]), 2)
                self.assertEqual(send.call_count, 4)

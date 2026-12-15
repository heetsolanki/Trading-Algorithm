import json
import unittest
from unittest.mock import Mock, patch

from trading.execution import CSV_HOST, CSV_PATHS, MegaBullClient, MegaBullExecutionError, PaperExecutionManager


HEADER = "tradingSymbol,instrumentName,instrumentToken\n"
WEEKLY = "NIFTY26D1525950CE,NIFTY 15 DEC 25950 CE,13520898\n"
MONTHLY = "BANKNIFTY26DEC64400PE,BANKNIFTY 29 DEC 64400 PE,13521154\n"
CONTRACTS = {
    "NSE:NIFTY26D1525950CE": dict(strike=25950, expiry="2026-12-15"),
    "NSE:BANKNIFTY26DEC64400PE": dict(strike=64400, expiry="2026-12-29"),
}


class InstrumentTests(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.client = MegaBullClient("private-fixture", transport=self.transport)
        self.http = self.enterContext(patch("trading.execution.http.client.HTTPSConnection"))
        self.sleep = self.enterContext(patch("trading.execution.time.sleep"))
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200
        self.response.length = None
        self.set_url("https://" + CSV_HOST + "/Instrument-default.csv")
        self.response.read.return_value = (HEADER + WEEKLY + MONTHLY + "NIFTY FIN SERVICE,NIFTY FIN SERVICE,257801\n").encode()

    def set_url(self, url):
        self.transport.return_value = 200, json.dumps({"downloadUrl": url}).encode()

    def test_verified_files_and_separate_keyless_download(self):
        for path in CSV_PATHS:
            with self.subTest(path=path):
                self.set_url("https://" + CSV_HOST + path)
                self.assertEqual(self.client.instrument_tokens(CONTRACTS), {
                    "NSE:NIFTY26D1525950CE": "13520898", "NSE:BANKNIFTY26DEC64400PE": "13521154"})
                self.transport.assert_called_with("GET", "/api/marketwatch/instruments", "private-fixture", None)
                self.http.assert_called_with(CSV_HOST, timeout=10)
                self.http.return_value.request.assert_called_with("GET", path)

    def test_rejects_untrusted_sources_without_a_download_or_secret_in_errors(self):
        for source in ("http://" + CSV_HOST, "https://" + CSV_HOST + ".invalid", "https://user@" + CSV_HOST,
                       "https://" + CSV_HOST + ":8443", "https://" + CSV_HOST + "/.."):
            self.set_url(source + "/Instrument.csv")
            with self.assertRaisesRegex(MegaBullExecutionError, "verified HTTPS"):
                self.client.instrument_tokens(CONTRACTS)
        for suffix in ("?signature=private-fixture", "#x", ".bak", "/../Instrument.csv"):
            self.set_url("https://" + CSV_HOST + "/Instrument.csv" + suffix)
            with self.assertRaises(MegaBullExecutionError) as err:
                self.client.instrument_tokens(CONTRACTS)
            self.assertNotIn("private-fixture", str(err.exception))
        for body in (b"[]", b"{}", b'{"downloadUrl":true}', b"broken"):
            self.transport.return_value = 200, body
            with self.assertRaises(MegaBullExecutionError):
                self.client.instrument_tokens(CONTRACTS)
        self.http.assert_not_called()
        self.sleep.assert_not_called()

    def test_schema_tokens_and_exact_contract_identity(self):
        for raw in (WEEKLY, HEADER.replace("instrumentName", "instrumentToken") + WEEKLY,
                    HEADER + WEEKLY + WEEKLY.replace("13520898", "123"), HEADER + WEEKLY + "INDEX,INDEX,13520898\n",
                    HEADER + WEEKLY.replace("13520898", "0"), HEADER + WEEKLY.replace("13520898", "１２"),
                    HEADER + WEEKLY.rstrip() + ",extra\n", HEADER + "x,y\n", HEADER + '"bad',
                    HEADER + WEEKLY.replace("25950 CE", "25900 CE"), HEADER + WEEKLY.replace("15 DEC", "16 DEC"),
                    HEADER + MONTHLY.replace("29 DEC", "30 DEC"), HEADER + WEEKLY.replace(" CE,", " PE,"),
                    HEADER + WEEKLY.replace(",NIFTY ", ",BANKNIFTY "), HEADER + "NIFTY FIN SERVICE,index,1\n"):
            with self.subTest(raw=raw):
                self.response.read.return_value = raw.encode()
                with self.assertRaises(MegaBullExecutionError):
                    self.client.instrument_tokens(CONTRACTS)
        self.sleep.assert_not_called()

    def test_transient_reads_retry_and_nontransient_errors_stop(self):
        self.transport.side_effect = [(503, b""), TimeoutError("private-fixture"), self.transport.return_value]
        self.assertEqual(len(self.client.instrument_tokens(CONTRACTS)), 2)
        self.assertEqual(self.transport.call_count, 3)
        self.transport.side_effect = None
        self.response.status = 503
        self.sleep.reset_mock()
        with self.assertRaisesRegex(MegaBullExecutionError, "HTTP 503.*Three read attempts"):
            self.client.instrument_tokens(CONTRACTS)
        self.assertEqual(self.sleep.call_count, 2)
        self.response.status = 200
        self.response.length = 2000
        with self.assertRaisesRegex(MegaBullExecutionError, "incomplete response"):
            self.client.instrument_tokens(CONTRACTS)
        for status in (301, 302, 403):
            self.response.status = status
            self.sleep.reset_mock()
            with self.assertRaisesRegex(MegaBullExecutionError, f"HTTP {status}"):
                self.client.instrument_tokens(CONTRACTS)
            self.sleep.assert_not_called()
        self.transport.return_value = 401, b"private-fixture"
        with self.assertRaisesRegex(MegaBullExecutionError, "monthly API key"):
            self.client.instrument_tokens(CONTRACTS)

    def test_order_schema_and_per_order_cancel_result(self):
        order = dict(instrument_token="123", qty=10, side="BUY", order_type="SL", trigger_price=12)
        self.transport.return_value = 200, b'{"id":1}'
        self.client.modify_order(1, **order)
        self.transport.assert_called_once_with("PUT", "/api/order/buysell/1", "private-fixture", {
            "instrumentToken": "123", "qty": 10, "type": "BUY", "orderType": "SL", "triggerPrice": 12, "duration": "MIS"})
        for changes in (dict(order_type="SL-M"), dict(trigger_price=None), dict(order_type="LIMIT"),
                        dict(instrument_token="NSE:NIFTY"), dict(trigger_price=float("nan"))):
            with self.assertRaises(MegaBullExecutionError):
                self.client.place_order(**(order | changes))
        self.assertEqual(self.transport.call_count, 1)
        for rows in ([], [{"id": 1, "status": "FAILED"}], [{"id": 2, "status": "SUCCESS"}]):
            self.transport.return_value = 200, json.dumps(rows).encode()
            with self.assertRaisesRegex(MegaBullExecutionError, "unconfirmed"):
                self.client.cancel_orders([1])
        self.transport.return_value = 200, b'[{"id":1,"status":"SUCCESS"}]'
        self.assertEqual(self.client.cancel_orders([1])[0]["status"], "SUCCESS")

    def test_reconciliation_requires_documented_fill_and_matching_order_identity(self):
        order = dict(id=11, type="BUY", qty=5, duration="MIS", instrumentToken="123", status="COMPLETE", price=10)
        position = dict(qty=5, duration="MIS", instrumentToken="123")
        for changes in (dict(price=None, avgPrice=10), dict(price=-1), dict(type="SELL"), dict(qty=4),
                        dict(duration="CNC"), dict(instrumentToken="321"), dict(id=True)):
            mgr = PaperExecutionManager(Mock())
            mgr.active_position = Mock(status="PENDING_ENTRY", entry_order_id=11, units=5, instrument_token="123")
            mgr.client.get_orders.return_value = dict(open=[], executed=[order | changes])
            mgr.client.get_positions.return_value = [position]
            with self.subTest(changes=changes), self.assertRaises(MegaBullExecutionError):
                mgr.reconcile()
            self.assertTrue(mgr.uncertain)
            self.assertEqual(mgr.active_position.status, "PENDING_ENTRY")
        self.transport.return_value = 503, b""
        with self.assertRaises(MegaBullExecutionError):
            self.client.place_order(instrument_token="123", qty=5, side="BUY", price=10)
        self.transport.assert_called_once()
        self.sleep.assert_not_called()

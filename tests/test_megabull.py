import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, call, patch

from trading.megabull import HOST, _summarize, capture_reads, verify_reads


class MegaBullReadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "account"
        self.key = "fixture-private-key"
        self.enterContext(patch.dict(os.environ, MEGABULL_API_KEY=self.key))
        self.connect = self.enterContext(patch("trading.megabull.http.client.HTTPSConnection"))

    def response(self, body, status=200):
        conn = MagicMock()
        response = conn.getresponse.return_value
        response.status, response.length = status, len(body)
        response.read.return_value = body
        return conn

    def test_read_only_routes_redaction_and_offline_verification(self):
        order = dict(id=8, qty=65, instrumentToken="123", status="PENDING")
        orders = self.response(json.dumps(dict(open=[order], executed=[dict(order, id=9, status="CANCELLED")])).encode())
        positions = self.response(b'[{"instrumentToken":"123","qty":0,"type":"NEUTRAL","duration":"MIS"}]')
        self.connect.side_effect = [orders, positions]
        report = capture_reads(self.root)
        self.assertTrue(report["both_reads_verified"])
        self.assertFalse(report["portfolio_reconciled"])
        self.assertFalse(report["entries_enabled"])
        self.assertEqual(report["reads"]["orders"]["summary"]["counts"], {"PENDING": 1, "CANCELLED": 1})
        self.assertEqual(report["reads"]["positions"]["summary"]["counts"], {"NEUTRAL": 1})
        self.assertEqual(self.connect.call_args_list, [call(HOST, timeout=15)] * 2)
        for conn, route in ((orders, "order"), (positions, "position")):
            conn.request.assert_called_once_with("GET", f"/api/{route}/my",
                                                 headers={"api-key": self.key, "Accept": "application/json"})
            conn.close.assert_called_once()
        self.assertNotIn(self.key, json.dumps(report))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(verify_reads(self.root, report["receipt"]), report)
        (self.root / report["receipt"] / "orders.bin").write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, "mismatch"):
            verify_reads(self.root, report["receipt"])

    def test_failure_preserves_first_read_and_stops_without_following_redirects(self):
        orders = self.response(b'{"open":[],"executed":[]}')
        denied = self.response(self.key.encode(), 402)
        self.connect.side_effect = [orders, denied]
        report = capture_reads(self.root)
        self.assertFalse(report["both_reads_verified"])
        self.assertEqual(report["reads"]["orders"]["summary"]["rows"], 0)
        self.assertIn("HTTP 402", report["reads"]["positions"]["error"])
        denied.getresponse.return_value.read.assert_not_called()
        for conn in (self.response(b'', 302), self.response(self.key.encode()), self.response(b'{}')):
            self.connect.side_effect = [conn]
            failure = capture_reads(self.root)
            self.assertEqual(set(failure["reads"]), {"orders"})
            self.assertFalse(failure["both_reads_verified"])
            self.assertNotIn(self.key, json.dumps(failure))
            for file in (self.root / failure["receipt"]).iterdir():
                self.assertNotIn(self.key.encode(), file.read_bytes())

    def test_missing_key_or_ambiguous_account_evidence(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "MEGABULL_API_KEY"):
            capture_reads(self.root)
        self.connect.assert_not_called()
        self.assertFalse(self.root.exists())
        for route, raw in (("orders", b'{"open":[],"open":[],"executed":[]}'),
                           ("orders", b'{"open":[],"executed":[{"id":1,"qty":65,"status":"PARTIAL","instrumentToken":"7"}]}'),
                           ("positions", b'[{"instrumentToken":"123","qty":-1,"type":"LONG","duration":"MIS"}]')):
            self.assertEqual(_summarize(route, raw)["quality"], "unrecognized response")

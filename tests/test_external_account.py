from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from trading.account_review import archived_flat_account, flat_session_review
from trading.execution import MegaBullExecutionError, PaperExecutionManager, TrackedPosition
from trading.history import IST


class AccountTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 18, 11, 5, tzinfo=IST)
        self.broker = Mock()
        self.manager = PaperExecutionManager(self.broker, on_trade_event=Mock())
        self.pos = TrackedPosition("intent", "sid", "1", "exampleCE", "123", "NIFTY", "CE", 65, 101,
                                   Decimal(78), Decimal(58), Decimal(122), Decimal(1400), Decimal(30),
                                   self.now.isoformat(), "normal")
        self.manager.active_position = self.pos
        self.buy = dict(id=101, status="COMPLETE", duration="MIS", type="BUY", qty=65, price=77.8,
                        instrumentToken="123", instrumentName="example", modifiedTimestamp=self.now.isoformat())
        self.flat = dict(instrumentToken="123", duration="MIS", qty=0, pl=-9, instrumentName="example")
        self.broker.get_orders.return_value = dict(open=[], executed=[self.buy])
        self.broker.get_positions.return_value = [self.flat | dict(qty=65)]

    def test_full_fill_and_concurrent_exit_requests(self):
        self.manager.reconcile(self.now)
        self.assertEqual(self.pos.status, "OPEN")
        def sell(**kwargs):
            self.broker.get_orders.return_value["open"] = [self.buy | dict(id=202,type="SELL",status="PENDING")]
            return dict(id=202)
        self.broker.place_order.side_effect = sell
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: self.manager.manage_open_position(125,self.now), range(2)))
        self.broker.place_order.assert_called_once()
        self.assertEqual(self.pos.status, "PENDING_EXIT")

    def test_contradictory_cancelled_quantity_retains_reservation(self):
        self.broker.get_positions.return_value = []
        self.broker.get_orders.return_value["executed"] = [self.buy | dict(status="CANCELLED",filledQty=30)]
        with self.assertRaises(MegaBullExecutionError):
            self.manager.reconcile(self.now)
        self.assertIs(self.manager.active_position, self.pos)
        self.assertTrue(self.manager.uncertain)

    def test_manual_quantity_change_prevents_exit(self):
        self.pos.status = "OPEN"
        for qty in (0, 30, 130, -65):
            with self.subTest(qty=qty):
                self.broker.get_positions.return_value = [self.flat | dict(qty=qty)]
                with self.assertRaises(MegaBullExecutionError):
                    self.manager.manage_open_position(125, self.now)
        self.broker.place_order.assert_not_called()

    def test_warning_only_on_changed_broker_evidence(self):
        for qty in (130, 130, 0, 0):
            self.broker.get_positions.return_value = [self.flat | dict(qty=qty)]
            self.assertFalse(self.manager.reconcile(self.now)["reconciled"])
        self.assertEqual(self.manager.on_trade_event.call_count, 2)
        self.assertEqual(self.pos.status, "PENDING_ENTRY")

    def test_flat_account_requires_matched_priced_legs(self):
        orders = self.broker.get_orders.return_value
        for change in (dict(price=0),dict(filledQty=30),dict(qty=66),dict(instrumentToken="456")):
            orders["executed"] = [self.buy, self.buy | dict(id=102,type="SELL") | change]
            with self.assertRaises(ValueError):
                flat_session_review(orders,[self.flat],[],self.pos,"2026-12-18")
        orders["executed"] = [self.buy, self.buy | dict(id=102,type="SELL")]
        result = flat_session_review(orders,[self.flat],[],self.pos,"2026-12-18")
        self.assertLess(Decimal(result["risk_adjustment"]),0)
        self.assertEqual(result["buys"],1)

    def test_prior_day_recovery_checks_digest_and_dated_account_report(self):
        orders = dict(open=[],executed=[self.buy,self.buy | dict(id=102,type="SELL")])
        raw = json.dumps(dict(orders=orders,positions=[self.flat],read_utc=self.now.isoformat())).encode()
        report = [self.flat | dict(qty=65)]
        with TemporaryDirectory() as folder:
            root = Path(folder)
            dest = root/sha256(raw).hexdigest()
            dest.mkdir()
            file = dest/"broker.json"
            file.write_bytes(raw)
            self.assertEqual(archived_flat_account(root,"2026-12-18",101,report), (orders,[self.flat]))
            with self.assertRaises(ValueError):
                archived_flat_account(root,"2026-12-18",101,[self.flat | dict(qty=130)])
            file.write_bytes(raw+b" ")
            with self.assertRaises(ValueError):
                archived_flat_account(root,"2026-12-18",101,report)

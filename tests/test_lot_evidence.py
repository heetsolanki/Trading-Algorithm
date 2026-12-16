import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading.history import IST
from trading.lot_evidence import BookQuote, CostedExitPlan, LegCosts, LotTerms, archived_one_lot, screen_one_lot
from trading.option_daily import PRIOR_BHAV, PRIOR_DAY, PRIOR_SHA256


class LotEvidenceTests(unittest.TestCase):
    def setUp(self):
        # Software-only boundary case. These records never reach a market archive or portfolio ledger.
        self.at = datetime(2026, 3, 9, 12, tzinfo=IST)
        self.symbol = "NSE:NIFTYTESTPE"
        identity = (self.symbol, "42", self.at.date())
        self.terms = LotTerms(*identity, self.at - timedelta(hours=4), "1"*64, "NIFTY", "PE",
                              date(2026, 3, 10), 10)
        self.quote = BookQuote(*identity, self.at, "2"*64, self.at, Decimal("148"), Decimal("150"), 10)
        cost = LegCosts(Decimal("6.50"), Decimal("3.50"), self.at.date(), self.at, "4"*64)
        self.plan = CostedExitPlan(*identity, self.at, "3"*64, self.quote.receipt_sha256, self.at, 10,
                                   self.quote.ask, Decimal("2"), Decimal("452"), cost, cost, cost)

    def screen(self, **overrides):
        records = dict(terms=self.terms, quote=self.quote, plan=self.plan)
        return screen_one_lot(self.symbol, self.at, **(records | overrides))

    def test_buy_ask_and_all_leg_costs_use_existing_policy(self):
        actual = self.screen()
        self.assertEqual(actual["status"], "WITHIN LOT LIMITS")
        self.assertEqual(Decimal(actual["capital_required_inr"]), 1510)
        self.assertEqual(Decimal(actual["planned_loss_inr"]), 1500)
        self.assertEqual(Decimal(actual["net_reward_inr"]), 3000)
        self.assertEqual(set(actual["source_receipts"].values()), {"1"*64, "2"*64, "3"*64, "4"*64})
        for leg, key in [("stop_cost", "trade_risk"), ("target_cost", "net_reward_to_risk")]:
            cost = replace(getattr(self.plan, leg), charges=Decimal("6.51"))
            result = self.screen(plan=replace(self.plan, **{leg: cost}))
            self.assertEqual(result["status"], "REJECTED")
            self.assertFalse(result["checks"][key])

    def test_missing_or_unavailable_inputs_never_price_a_lot(self):
        for name, record in [("terms", self.terms), ("quote", self.quote), ("plan", self.plan)]:
            for unusable in [None, replace(record, available_at=None),
                             replace(record, available_at=self.at + timedelta(microseconds=1)),
                             replace(record, session=self.at.date()-timedelta(days=1))]:
                with self.subTest(name=name, unusable=unusable):
                    result = self.screen(**{name: unusable})
                    self.assertEqual(result["status"], "INSUFFICIENT DATA")
                    self.assertNotIn("net_reward_inr", result)
                    self.assertNotIn(record.receipt_sha256, result["source_receipts"].values())

    def test_quote_depth_age_expiry_and_cost_basis(self):
        for changes in [dict(quote=replace(self.quote, ask_units=9)),
                        dict(quote=replace(self.quote, observed_at=self.at-timedelta(microseconds=1))),
                        dict(terms=replace(self.terms, expiry=date(2026, 3, 8))),
                        dict(plan=replace(self.plan, units=20)), dict(plan=replace(self.plan, entry_ask=Decimal("99"))),
                        dict(plan=replace(self.plan, quote_sha256="4"*64)), dict(plan=replace(self.plan, entry_cost=None)),
                        dict(plan=replace(self.plan, stop_cost=replace(self.plan.stop_cost, slippage=None)))]:
            with self.subTest(changes=changes):
                result = self.screen(**changes)
                self.assertEqual(result["status"], "INSUFFICIENT DATA")
                self.assertNotIn("planned_loss_inr", result)
        for changes in [dict(quote=replace(self.quote, instrument_id="43")), dict(plan=replace(self.plan, symbol="other")),
                        dict(quote=replace(self.quote, bid=self.quote.ask + Decimal("0.05"))), dict(terms=replace(self.terms, lot_size=True)),
                        dict(plan=replace(self.plan, target_cost=replace(self.plan.target_cost, charges=Decimal("-1"))))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.screen(**changes)
        self.at = self.at.replace(hour=16)
        self.assertIn("outside verified F&O trading hours", self.screen()["blockers"])

    def test_future_leg_cost_is_rejected_even_when_quote_and_exit_plan_are_current(self):
        for name in ("entry", "stop", "target"):
            key = name + "_cost"
            leg = getattr(self.plan, key)
            for changed in [replace(leg, available_at=self.at+timedelta(microseconds=1)),
                            replace(leg, session=self.at.date()+timedelta(days=1))]:
                with self.subTest(name=name, leg=changed):
                    result = self.screen(plan=replace(self.plan, **{key: changed}))
                    self.assertEqual(result["status"], "INSUFFICIENT DATA")
                    self.assertNotIn(name + " costs", result["source_receipts"])
                    self.assertNotIn("capital_required_inr", result)

    def test_archived_terms_do_not_supply_intraday_quotes_or_current_terms(self):
        symbol = "NSE:NIFTY2631024000CE"
        row = dict(TckrSymb="NIFTY", OptnTp="CE", FinInstrmId="42", NewBrdLotQty="10", FininstrmActlXpryDt="2026-03-10")
        with patch("trading.lot_evidence._exchange_rows", return_value={symbol: row}) as read:
            result = archived_one_lot(Path("."), symbol, self.at)
            read.assert_called_once_with(Path("."), PRIOR_BHAV, PRIOR_SHA256, PRIOR_DAY, {symbol})
            self.assertEqual(result["prior_session_terms"]["lot_size"], 10)
            self.assertEqual(result["status"], "INSUFFICIENT DATA")
            self.assertEqual(result["source_receipts"], {})
            for at, ticker in [(self.at.replace(day=6), symbol), (self.at, "unknown")]:
                with self.assertRaises(ValueError):
                    archived_one_lot(Path("."), ticker, at)
            self.assertEqual(read.call_count, 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(archived_one_lot(root, symbol, self.at)["prior_session_terms"])
            (root/PRIOR_BHAV).write_bytes(b"changed fixture")
            with self.assertRaisesRegex(ValueError, "checksum"):
                archived_one_lot(root, symbol, self.at)

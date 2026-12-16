import unittest
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from trading.offline_decision import offline_decision
from trading.policy import LongLot, assess_minimum_lot


class OfflineDecisionTests(unittest.TestCase):
    def test_unregistered_or_naive_cutoff_does_not_read_the_archive(self):
        with patch("trading.offline_decision.replay_catalog_sessions") as replay:
            for cutoff in ("2026-03-09T12:00", "2026-03-16T12:00+05:30"):
                with self.assertRaises(ValueError):
                    offline_decision(Path("unused"), datetime.fromisoformat(cutoff))
            replay.assert_not_called()

    def test_costs_and_lot_constraints_at_fixed_policy_limits(self):
        # Software-only fixture. The three friction amounts cover the entire indicated leg.
        lot = LongLot("BUY PE", 10, Decimal("150"), Decimal("2"), Decimal("452"),
                      Decimal("10"), Decimal("10"), Decimal("10"))
        result = assess_minimum_lot(lot)
        self.assertEqual(result["status"], "WITHIN LOT LIMITS")
        self.assertEqual(result["planned_loss_inr"], "1500")
        self.assertEqual(result["net_reward_inr"], "3000")
        self.assertEqual(result["capital_required_inr"], "1510")
        for changed, key in ((replace(lot, stop_exit_friction=Decimal("10.01")), "trade_risk"),
                             (replace(lot, target_exit_friction=Decimal("10.01")), "net_reward_to_risk"),
                             (replace(lot, lot_size=501), "baseline_capital"), (replace(lot, side="SELL PE"), "long_only")):
            rejected = assess_minimum_lot(changed)
            self.assertEqual(rejected["status"], "REJECTED")
            self.assertFalse(rejected["checks"][key])
        for invalid in (replace(lot, lot_size=True), replace(lot, entry=Decimal("NaN")),
                        replace(lot, stop=lot.entry), replace(lot, entry_friction=Decimal("-1"))):
            with self.assertRaises(ValueError):
                assess_minimum_lot(invalid)
        self.assertEqual(assess_minimum_lot(None)["status"], "INSUFFICIENT DATA")

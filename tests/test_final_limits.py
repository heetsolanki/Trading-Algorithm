"""Boundary cases for the revised operating limits and unchanged qualification gates."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading.costs import leg_charges, policy_fingerprint
from trading.execution import PaperExecutionManager, TrackedPosition
from trading.history import IST
from trading.policy import APPROVED_POLICY, LongLot, remaining_limits, assess_minimum_lot
from trading.runtime import TradingRuntime
from trading.strategies import default_strategies
from trading.validation import DEFAULT_CRITERIA, qualify_strategy_stage_a, qualify_strategy_stage_b


class FinalLimitsTests(TestCase):
    def test_interacting_limits(self):
        self.assertEqual(DEFAULT_CRITERIA.max_drawdown_inr, 5000)
        self.assertEqual(APPROVED_POLICY.baseline_drawdown_limit_inr, 7500)
        for loss, room in [(0, 1500), (1500, 1500), (2000, 1000), (2500, 500), (3000, 0)]:
            self.assertEqual(remaining_limits(-D(loss), -D(loss))["available_risk"], room)
        for field, cap in (("daily_pnl", 3000), ("cumulative_pnl", 7500), ("open_risk", 1500)):
            for delta in (D("-.01"), D(0), D(".01")):
                value = cap + delta
                limits = remaining_limits(**{field: value if field == "open_risk" else -value})
                self.assertEqual(limits["available_risk"], max(D(0), -delta))
        self.assertEqual(remaining_limits(D(-1500), D(-7300), D(1000))["available_risk"], 200)
        self.assertEqual(remaining_limits(D(5000), D(5000))["available_risk"], 1500)

    def test_capital_includes_friction_to_the_paisa(self):
        lot = LongLot("BUY CE", 10, D(4999), D(4950), D(5200), D(10), D(10), D(10))
        for value in ("9.99", "10", "10.01"):
            result = assess_minimum_lot(replace(lot, entry_friction=D(value)))
            self.assertEqual(result["status"] == "WITHIN LOT LIMITS", D(value) <= 10)

    def test_realized_boundary_latches_survive_rebound_and_restart(self):
        now = datetime(2026, 12, 16, 12, tzinfo=IST)
        for delta in (D("-.01"), D(0), D(".01")):
            mgr = PaperExecutionManager(Mock())
            mgr._roll_session_if_needed(now)
            exit_price = D(90)
            cost = leg_charges(D(100), 30, "BUY")["total_charges"]
            net = (exit_price - 100) * 30 - cost - leg_charges(exit_price, 30, "SELL")["total_charges"]
            mgr.realized_pnl_today = -3000 - delta - net
            mgr.total_realized_pnl = -7500 - delta - net
            pos = TrackedPosition("test", "s", "1", "fixture", "1", "BANKNIFTY", "CE",
                                  30, 1, D(100), D(95), D(120), D(220), cost, now.isoformat(), "test")
            mgr.active_position = pos
            review = mgr._finalize_closed_position(exit_price, now)
            self.assertFalse(review["post_trade_review"]["within_planned_risk"])
            self.assertEqual(mgr.daily_stop, delta >= 0)
            self.assertEqual(mgr.intervention_required, delta >= 0)
            if delta != 0:
                continue
            mgr.active_position = replace(pos, intent_id="second")
            mgr._finalize_closed_position(D(120), now)
            self.assertTrue(mgr.daily_stop and mgr.intervention_required)
            with TemporaryDirectory() as tmp:
                rt = TradingRuntime(var_root=Path(tmp), execution_manager=mgr, use_db=False)
                rt.save_state()
                new = PaperExecutionManager(Mock())
                restarted = TradingRuntime(var_root=Path(tmp), execution_manager=new, use_db=False)
                restarted.detect_uncertain_restart()
                new._roll_session_if_needed(now)
                self.assertTrue(new.daily_stop and new.intervention_required)
                self.assertEqual(new.completed_today, 2)
                new._roll_session_if_needed(now + timedelta(days=1))
                self.assertFalse(new.daily_stop)
                self.assertTrue(new.intervention_required)
                self.assertEqual(new.completed_today, 0)
                self.assertEqual(new.total_realized_pnl, mgr.total_realized_pnl)

    def test_stage_a_thresholds_at_full_precision(self):
        # Isolate comparisons only. These local objects never go into the registry.
        for delta in (-.000001, 0, .000001):
            step = -1 if delta < 0 else 1 if delta > 0 else 0
            metrics = dict(profit_factor=1.15 + delta, max_drawdown_inr=5000 + delta)
            bt = dict(data_fidelity="observed_option_series", trade_count=1, metrics=metrics)
            wf = dict(status="COMPLETED", folds=[dict(missing_marks=0)] * (3+step),
                      holdout=dict(metrics=dict(trade_count=1, net_pnl_inr=delta), missing_marks=0),
                      oos_trade_count=20+step, oos_expectancy_inr=15+delta, oos_t_stat=1.65+delta,
                      positive_fold_ratio=.5+delta)
            sens = dict(variants=[], stable=True, status="PASSED")
            data = {"fixture": {0: dict(bid=10, ask=11, bid_qty=30, ask_qty=30)}}
            with (patch("trading.validation.run_backtest", return_value=bt),
                  patch("trading.validation.walk_forward_validate", return_value=wf),
                  patch("trading.validation.parameter_sensitivity_check", return_value=sens)):
                result = qualify_strategy_stage_a(default_strategies()[0], [], [], option_series=data)
            checks = result["checks"]
            for key in ("walk_forward_folds", "oos_sample_size", "oos_expectancy", "multiple_testing_t_stat",
                        "walk_forward_consistency", "profit_factor"):
                self.assertEqual(checks[key], delta >= 0)
            self.assertEqual(checks["drawdown_limit"], delta < 0)
            self.assertEqual(checks["untouched_holdout"], delta > 0)

    def test_stage_b_boundaries(self):
        for delta in (-.0001, 0, .0001):
            def evaluate(pnls):
                return qualify_strategy_stage_b([dict(net_pnl_inr=v) for v in pnls], stage_a_eligible=True)
            with patch("trading.validation._t_stat", return_value=1.65+delta):
                result = evaluate([10+delta]*20)
                self.assertEqual(result["checks"]["net_expectancy"], delta >= 0)
                self.assertEqual(result["checks"]["t_stat"], delta >= 0)
                self.assertEqual(evaluate([115+delta, -100] + [0]*18)["checks"]["profit_factor"], delta >= 0)
                self.assertEqual(evaluate([-5000-delta] + [0]*19)["checks"]["drawdown_limit"], delta < 0)
            count = 19 if delta < 0 else 20 if delta == 0 else 21
            self.assertEqual(evaluate([100]*count)["status"] == "INSUFFICIENT DATA", count < 20)

    def test_eod_exposes_verified_policy_and_unavailable_registry(self):
        with TemporaryDirectory() as tmp:
            rt = TradingRuntime(var_root=Path(tmp), use_db=False)
            day = datetime(2026, 12, 16, 15, 31, tzinfo=IST)
            report = rt.run_post_market(day, create_backup=False)
            self.assertEqual(report["policy_sha256"], policy_fingerprint())
            self.assertEqual(report["policy"]["daily_loss_limit_inr"], 3000)
            progress = report["qualification_progress"]
            self.assertEqual(progress["experiment_error"], "registry_unconfigured")
            self.assertIn("entries_closed", progress["paper_blockers"])
            self.assertEqual(progress["criteria"]["max_drawdown_inr"], 5000)
            self.assertFalse(progress["paper_ready"])

"""Risk and read-only progress regressions. No external broker or Telegram traffic."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from trading.archive import json_digest
from trading.costs import DEFAULT_COST_SCHEDULE, leg_charges, policy_fingerprint
from trading.dashboard import DashboardState
from trading.execution import PaperExecutionManager
from trading.feasibility import feasibility
from trading.history import IST
from trading.opportunity import _select_strikes_for_signal
from trading.policy import APPROVED_POLICY, LongLot, assess_long_position, remaining_limits
from trading.progress import registry_snapshot
from trading.runtime import TradingRuntime
from trading.session_evidence import assess, load_observations
from trading.strategies import default_strategies
from trading.telegram import TelegramConfig, TelegramService, format_research


class RiskTests(TestCase):
    def test_paisa_boundaries_and_proportional_reward(self):
        self.assertEqual(APPROVED_POLICY.planned_trade_risk_inr * 100, APPROVED_POLICY.starting_capital_inr * 3)
        for loss in ("799.99", "800", "999.99", "1000", "1000.01", "1499.99", "1500", "1500.01"):
            for delta in ("-0.01", "0", "0.01"):
                reward = 2 * D(loss) + D(delta)
                lot = LongLot("BUY CE", 10, D("100"), D("25"), D("410"), D("10"),
                              D(loss) - 760, 3090 - reward)
                result = assess_long_position(lot, 1)
                self.assertEqual(result["checks"]["trade_risk"], D(loss) <= 1500)
                self.assertEqual(result["checks"]["net_reward_to_risk"], D(delta) >= 0)
                self.assertEqual(result["status"] == "WITHIN LOT LIMITS", D(loss) <= 1500 and D(delta) >= 0)

    def test_remaining_limits_and_capital(self):
        lot = LongLot("BUY CE", 10, D("100"), D("22"), D("262"), D(10), D(10), D(10))
        self.assertFalse(assess_long_position(replace(lot, stop=D("22.01")), 1)["checks"]["exchange_ticks"])
        limits = remaining_limits(D("-2200"), D("-6700"), D("700"))
        self.assertEqual(limits["available_risk"], 800)
        self.assertEqual(assess_long_position(lot, 1, limits=limits)["status"], "WITHIN LOT LIMITS")
        for kwargs in (dict(daily_pnl=D("-2200.01")), dict(cumulative_pnl=D("-6700.01")), dict(open_risk=D("700.01"))):
            self.assertEqual(assess_long_position(lot, 1, limits=remaining_limits(**kwargs))["status"], "REJECTED")
        self.assertEqual(remaining_limits(D(-3000))["available_risk"], 0)
        self.assertEqual(remaining_limits(D(1000), D(1000))["available_risk"], 1500)
        lot = replace(lot, entry=D(4900), stop=D(4850), target=D(5050))
        self.assertFalse(assess_long_position(lot, 1, limits=remaining_limits(D(0), D(-1000)))["checks"]["available_capital"])

    def test_current_fees_and_tick_sizing(self):
        sell = leg_charges(D("100"), 100000, "SELL")
        self.assertEqual(sell["stt"], 15000)
        self.assertEqual(sell["exchange_txn"], D("3552.99"))
        self.assertEqual(sell["ipft"], D(".01"))
        self.assertEqual(sell["sebi"], 10)
        self.assertEqual(sell["brokerage"], 20)
        self.assertEqual(sell["gst"], D("644.94"))
        self.assertEqual(leg_charges(D("100"), 100000, "BUY")["stamp_duty"], 300)
        for size, price in ((65, 40), (30, 110)):
            sig = Mock(underlying="NIFTY", option_side="CE", stop_loss_pct=.25, target_rr=2.5)
            row = dict(side="CE", strike=1, ask=price, bid=price-.15, ask_qty=size, lot_size=size)
            options, _ = _select_strikes_for_signal(sig, [row], 1, lot_size=1)
            chosen = options[0]
            self.assertEqual(chosen["lots"] * chosen["lot_size"], size)
            for field in ("entry_ask", "stop_bid", "target_bid"):
                self.assertEqual(D(chosen[field]) % D(".05"), 0)
            plan = chosen["risk_screen"]
            self.assertLessEqual(D(plan["planned_loss_inr"]), 1500)
            self.assertGreaterEqual(D(plan["net_reward_inr"]), 2 * D(plan["planned_loss_inr"]))
            self.assertEqual(D(plan["planned_loss_inr"]), D(plan["gross_risk_inr"]) + D(plan["loss_cost_inr"]))
            for changed in (dict(ask=price+.01), dict(ask_qty=size-1), dict(lot_size=0), dict(lot_size=1.5)):
                self.assertFalse(_select_strikes_for_signal(sig, [row | changed], 1, lot_size=1)[0])

    def test_order_boundary_reprices_and_restores_daily_capacity(self):
        now = datetime.now(timezone.utc)
        mgr = PaperExecutionManager(Mock())
        mgr._roll_session_if_needed(now)
        mgr.realized_pnl_today = D("-2400")
        mgr.completed_today = 2
        mgr.total_realized_pnl = D("-6800")
        sig = Mock(underlying="NIFTY", option_side="CE", stop_loss_pct=.25, target_rr=2.5)
        row = dict(side="CE", strike=1, ask=50, bid=49.95, ask_qty=65)
        option = _select_strikes_for_signal(sig, [row], 1, lot_size=65)[0][0]
        sel = dict(option, option_symbol="fixture", planned_loss_inr=option["risk_screen"]["planned_loss_inr"])
        self.assertFalse(_select_strikes_for_signal(sig, [row], 1, lot_size=65, limits=mgr.risk_limits())[0])
        with TemporaryDirectory() as root:
            rt = TradingRuntime(var_root=Path(root), use_db=False, execution_manager=mgr)
            rt.save_state()
            reboot = TradingRuntime(var_root=Path(root), use_db=False, execution_manager=PaperExecutionManager(Mock()))
            reboot.detect_uncertain_restart()
            mgr = reboot.exec_mgr
            self.assertEqual(mgr.completed_today, 2)
            self.assertEqual(mgr.risk_limits()["available_risk"], 600)
            self.assertEqual(mgr.risk_limits()["drawdown"], 700)
            for change in ({}, {"lots": 2}, {"entry_ask": "50.01"}, {"planned_loss_inr": "1"}):
                plan = dict(decision="TRADE CANDIDATE", decision_sha256="test", selected_opportunity=sel | change)
                self.assertEqual(mgr.submit_entry(plan, at=now)["status"], "BLOCKED")
            mgr.client.place_order.assert_not_called()

    def test_grid_and_configuration_identity(self):
        self.assertEqual([feasibility(s, [30, 65])["feasible_sizes"] for s in default_strategies()],
                         [[30, 65]] * 8)
        self.assertEqual(feasibility(default_strategies()[0], [])["status"], "unavailable")
        current = policy_fingerprint()
        for cap in (500, 1000):
            old = replace(APPROVED_POLICY, planned_trade_risk_inr=cap, daily_loss_limit_inr=1000,
                          baseline_drawdown_limit_inr=5000, aggregate_open_risk_limit_inr=1000)
            with patch("trading.costs.APPROVED_POLICY", old):
                self.assertNotEqual(current, policy_fingerprint())
        with patch("trading.costs.DEFAULT_COST_SCHEDULE", replace(DEFAULT_COST_SCHEDULE, brokerage_per_order=D("21"))):
            self.assertNotEqual(current, policy_fingerprint())


class ResearchTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "live").mkdir()
        self.s = default_strategies()[1]
        self.rt = TradingRuntime(var_root=self.root, strategies=[self.s], use_db=True)
        self.dash = DashboardState(self.rt)
        self.now = datetime(2026, 12, 16, 12, tzinfo=IST)
        self.rt.state.active_session = "2026-12-16"
        self.rt.contracts = {"fixture": dict(lot_size=65)}
        self.rt.state.decision_log.append(dict(as_of_utc=self.now.isoformat(), policy_sha256=policy_fingerprint(),
            research=dict(strategies=[dict(strategy_id=self.s.strategy_id, version=self.s.version, signals=[{}, {}],
                                            blockers=[], selected={"fixture": True}, rejections=[], eligible_options=1)])))
        timer = self.enterContext(patch("trading.dashboard.datetime", wraps=datetime))
        timer.now.side_effect = lambda zone: self.now.astimezone(zone)
        self.report = assess(self.s, load_observations(self.root / "live"))
        self.row = dict(status="completed", report=self.report, assessed_at=self.now.isoformat(),
                        forward=dict(status="awaiting_stage_a", observed_paper_trades=0))
        self.registry = self.enterContext(patch("trading.progress.registry_snapshot",
                                               return_value={self.s.strategy_id: self.row}))

    def test_shared_read_only_progress(self):
        service = TelegramService(self.dash, config=TelegramConfig.from_env({}))
        with (patch.object(self.dash, "refresh_connectivity", side_effect=AssertionError),
              patch.object(self.rt, "qualify", side_effect=AssertionError),
              patch.object(self.rt, "save_state", side_effect=AssertionError)):
            status = self.dash.strategies()
            self.assertEqual(status, self.dash.research()["progress"])
            message = service._dispatch_command("/research", user_id=1, chat_id=1, now_ts=self.now.timestamp())
        self.assertEqual(message, format_research(status))
        for phrase in ("1 evaluations", "2 signals", "1 hypothetical", "₹1,500", "3%", "₹3,000", "₹7,500", "0/360", "0/20 paper",
                       "0/20", "Insufficient evidence", "blocked", "parameter_sensitivity", self.now.isoformat()):
            self.assertIn(phrase, message)
        self.assertFalse(self.rt.state_file.exists())
        self.assertFalse(self.rt.qualified_strategy_ids)

    def test_missing_inventory_registry_pending_and_operational_errors(self):
        with patch("trading.dashboard.load_observations", side_effect=PermissionError("private")):
            message = format_research(self.dash.strategies())
            self.assertIn("inventory unavailable", message)
            self.assertNotIn("0/360", message)
            self.assertNotIn("private", message)
        self.registry.return_value = {}
        self.assertIn("Stage A · pending", format_research(self.dash.strategies()))
        self.registry.side_effect = PermissionError("private")
        text = format_research(self.dash.strategies())
        self.assertIn("registry_unavailable", text)
        self.assertIn("unavailable/20", text)
        self.assertNotIn("private", text)

    def test_intraday_growth_preserves_assessed_cohort_and_experimental_authority(self):
        self.rt.experimental_reports[self.s.strategy_id] = self.report["qualification_sha256"]
        self.rt.assessment_status[self.s.strategy_id] = "running"
        snapshot = self.dash.strategies()
        self.assertEqual(snapshot["theoretical_minimum_sessions"], 10)
        self.assertFalse(snapshot["live_authorized"])
        for changes, label in ((dict(total=12), "new_incomplete_evidence"),
                               (dict(total=360, complete=["2026-12-16"]), "new_complete_sessions")):
            with patch.object(self.dash, "_inventory", return_value=(snapshot["inventory"] | changes, [65])):
                row = self.dash.strategies()["strategies"][0]
                self.assertEqual(row["assessment_status"], label)
                self.assertEqual(row["qualification"], self.report)
                self.assertTrue(row["reassessment_running"])
                self.assertTrue(row["experimental_authorized"])
                self.assertFalse(row["qualified_authorized"])

    def test_stale_evidence_and_performance_are_distinct(self):
        self.report["coverage"]["valid_paired_minutes"] = 90
        status = self.dash.strategies()["strategies"][0]
        self.assertEqual(status["assessment_status"], "stale_evidence")
        self.assertIsNone(status["oos"])
        self.report["coverage"]["valid_paired_minutes"] = 0
        self.report.update(status="REJECTED", validation_failures=["profit_factor"])
        self.assertIn("Failed checks · profit_factor", format_research(self.dash.strategies()))
        self.assertFalse(self.dash.strategies()["paper_ready"])

    def test_old_policy_cannot_authorize_or_reuse_holdout(self):
        s = self.s
        q = self.report
        q.update(stage_a_eligible=True, lifecycle_state="paper_entry_eligible", status="STAGE_A_ELIGIBLE",
                 policy_sha256="0"*64, walk_forward={"holdout_sessions": ["sealed"]})
        q.pop("qualification_sha256")
        q["qualification_sha256"] = json_digest(q)
        conn = Mock()
        row = (q["lifecycle_state"], s.parameters, q["qualification_sha256"], q)
        conn.execute.return_value.fetchall.return_value = [(s.strategy_id, s.version, *row, self.now)]
        with patch("trading.catalog.database") as db, patch("trading.progress.evaluate_forward", return_value={}):
            db.return_value.__enter__.return_value = conn
            self.assertEqual(registry_snapshot([s])[s.strategy_id]["status"], "stale_frozen_holdout")
        self.rt._registry_rows = Mock(return_value={(s.strategy_id, s.version): row})
        with patch("trading.runtime.assess", side_effect=AssertionError):
            self.rt.load_qualifications()
            self.assertEqual(self.rt.qualify([s], changed_only=True), {})
            self.assertFalse(self.rt.qualified_strategy_ids)
            with self.assertRaises(ValueError):
                self.rt.register_qualified_strategy(q)

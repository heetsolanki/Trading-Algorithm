"""Isolated deterministic fault injection. No broker, live catalog or user archive writes."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from trading.backtester import precompute_intel_timeline
from trading.backup import backup_full_system, verify_and_restore_backup
from trading.dashboard import DashboardState
from trading.execution import MegaBullClient, MegaBullExecutionError, MegaBullNetworkError, PaperExecutionManager
from trading.history import IST, SYMBOLS
from trading.indicators import Bar
from trading.live_data import FyersLiveClient, LiveDataError, RateLimiter, read_megabull_account
from trading.opportunity import _select_strikes_for_signal
from trading.runtime import TradingRuntime
from trading.strategies import VolatilityExpansionBreakout, default_strategies
from trading.validation import qualify_strategy_stage_a, qualify_strategy_stage_b
from test_session_integration import Feed, NOW


def simulated(days=1, minutes=60, losing_holdout=False):
    """A widening synthetic range that triggers the unchanged volatility rule."""
    nifty, bank, series = [], [], {"NSE:NIFTYTESTCE": {}}
    for day in range(days):
        opened = datetime(2026, 3, 9, 9, 15, tzinfo=IST) + timedelta(days=day + 2 * (day // 5))
        for i in range(minutes):
            start = opened + timedelta(minutes=i)
            at = start + timedelta(minutes=1)
            spot = 24000 + (i % 2) + max(0, min(i, 60) - 29) * 5 + (i % 2) * 6 * (i >= 30)
            nifty.append(Bar(start, at, spot, spot + 1, spot - 1, spot, 0))
            bank.append(Bar(start, at, 52000, 52001, 51999, 52000, 0))
            ask = (15 if losing_holdout and day >= 8 else 46) if i % 2 else 25 + (day % 3) * .2
            series["NSE:NIFTYTESTCE"][at] = dict(strike=24050, bid=round(ask - .05, 2), ask=ask,
                                                 ask_qty=130, bid_qty=130, lot_size=65)
    return nifty, bank, series


class ResilienceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("trading.live_data.time.sleep"))

    def test_interruption_grid_fresh_receipts_and_no_duplicate_decisions(self):
        for duration in (10, 30, 60, 300):
            for lost in ({"fyers"}, {"megabull"}, {"fyers", "megabull"}):
                with self.subTest(seconds=duration, lost=lost):
                    root = self.root / (str(duration) + "-".join(sorted(lost)))
                    feed = Feed()
                    feed.rows.extend([[feed.rows[-1][0] + 60 * i, 10, 12, 9, 11, 0] for i in range(1, 7)])
                    history = feed.history
                    broker = Mock()
                    broker.get_orders.return_value = dict(open=[], executed=[])
                    broker.get_positions.return_value = []
                    client = FyersLiveClient(sdk_client=feed, snapshot_dir=root / "live",
                                             rate_limiter=RateLimiter(per_second=100, per_minute=500))
                    rt = TradingRuntime(var_root=root, fyers_client=client, use_db=False,
                                        execution_manager=PaperExecutionManager(broker))
                    start = NOW.astimezone(timezone.utc)
                    for provider in lost:
                        rt.record_connectivity(dict(checked_utc=start.isoformat(),
                                                    **{provider: dict(connected=False, status="unreachable")}))
                    with (patch("trading.live_data.datetime", wraps=datetime) as clock,
                          patch("trading.live_data.time.monotonic", side_effect=lambda: clock.now.return_value.timestamp())):
                        for sec in [*range(0, duration, 60), duration]:
                            at = start + timedelta(seconds=sec)
                            clock.now.return_value = at
                            failed = sec < duration
                            feed.history = Mock(side_effect=TimeoutError("private")) if failed and "fyers" in lost else history
                            broker.get_orders.side_effect = socket.gaierror("private") if failed and "megabull" in lost else None
                            health, _ = read_megabull_account(broker)
                            self.assertEqual(health["connected"], not (failed and "megabull" in lost))
                            rt.advance_session(at)
                            self.assertEqual(bool(rt.state.consecutive_data_failures), failed and "fyers" in lost)
                        rt.advance_session(at)
                    for provider in lost:
                        event, = rt.record_connectivity(dict(checked_utc=at.isoformat(),
                                                            **{provider: dict(connected=True, status="connected")}))
                        self.assertEqual(event["downtime_seconds"], duration)
                    expected = 1 if "fyers" in lost else 1 + duration // 60
                    self.assertEqual(len(list((root / "live").glob("paired_*.json"))), expected)
                    self.assertNotIn("private", rt.state_file.read_text())
                    self.assertEqual(rt.last_poll_minute, at.replace(second=0, microsecond=0))
                    broker.place_order.assert_not_called()

    def test_health_read_retries_are_sanitized_and_rate_limited(self):
        transport = Mock(side_effect=[TimeoutError("private"), (503, b"private"),
                                     (200, b'{"open":[],"executed":[]}'), (200, b'[]')])
        client = MegaBullClient("private", transport=transport)
        health, _ = read_megabull_account(client)
        self.assertTrue(health["connected"])
        self.assertEqual(health["attempts"], 3)
        self.assertEqual(health["http_status"], 503)
        rt = TradingRuntime(var_root=self.root, use_db=False)
        event, = rt.record_connectivity({"megabull": health})
        self.assertEqual(event["kind"], "retry_recovered")
        self.assertNotIn("private", rt.state_file.read_text())
        for status, name in ((401, "auth_failed"), (403, "access_denied"), (429, "rate_limited")):
            call = Mock(return_value=(status, b"private"))
            client = MegaBullClient("private", transport=call)
            self.assertEqual(read_megabull_account(client)[0]["status"], name)
            if status == 429:
                read_megabull_account(client)
            self.assertEqual(call.call_count, 1)

    def test_transient_instrument_error_rechecks_but_schema_failure_stays_locked(self):
        broker = Mock()
        broker.get_orders.return_value = dict(open=[], executed=[])
        broker.get_positions.return_value = []
        broker.instrument_tokens.side_effect = [MegaBullNetworkError("retry"), {"test": "1"}]
        rt = TradingRuntime(mode="paper", var_root=self.root, use_db=False,
                            fyers_client=FyersLiveClient(sdk_client=Feed()),
                            execution_manager=PaperExecutionManager(broker))
        self.addCleanup(rt._paper_worker.shutdown)
        rt.contracts = {"test": {"expiry": "2026-03-10"}}
        self.assertFalse(rt.run_pre_market(NOW)["ready"])
        self.assertFalse(rt.run_pre_market(NOW + timedelta(minutes=1))["ready"])
        self.assertTrue(rt.run_pre_market(NOW + timedelta(minutes=2))["ready"])
        rt.invalidate_preflight()
        broker.instrument_tokens.side_effect = MegaBullExecutionError("schema")
        for offset in (3, 10):
            self.assertFalse(rt.run_pre_market(NOW + timedelta(minutes=offset))["ready"])
        self.assertEqual(broker.instrument_tokens.call_count, 3)

    def test_expiry_rate_limit_and_malformed_depth(self):
        feed = Feed()
        client = FyersLiveClient(sdk_client=feed, rate_limiter=RateLimiter(per_second=100))
        feed.history = Mock(return_value={"s": "error", "code": 429})
        for _ in range(2):
            with self.assertRaises(LiveDataError):
                client.completed_bars("NIFTY", NOW)
        feed.history.assert_called_once()
        feed.depth = Mock(return_value={"s": "ok", "d": {}})
        with self.assertRaises(LiveDataError):
            FyersLiveClient(sdk_client=feed).executable_chain("NIFTY", 11)

    def test_dashboard_quote_success_does_not_mask_failed_depth(self):
        rt = TradingRuntime(var_root=self.root, use_db=False)
        rt.state.consecutive_data_failures = 1
        dash = DashboardState(rt)
        dash.last_connectivity = dict(checked_utc=NOW.isoformat(), fyers=dict(connected=True),
                                      megabull=dict(connected=True))
        with patch("trading.dashboard.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            self.assertEqual(dash.overview()["connectivity"]["fyers"]["status"], "degraded")
            rt.state.consecutive_data_failures = 0
            rt.last_poll_minute = NOW.replace(second=0)
            self.assertTrue(dash.overview()["connectivity"]["ready_for_shadow"])
            clock.now.return_value = NOW + timedelta(minutes=5)
            self.assertFalse(dash.overview()["connectivity"]["ready_for_paper"])

    def test_session_warmup_resets_and_holdout_can_reject(self):
        n, b, series = simulated(11, losing_holdout=True)
        timeline = precompute_intel_timeline(n[:61], b[:61])
        self.assertEqual(timeline[n[60].available_at_utc]["indices"][SYMBOLS["NIFTY"]]["bar_count_1m"], 1)
        report = qualify_strategy_stage_a(VolatilityExpansionBreakout(), n, b, option_series=series, trials_tested=7)
        self.assertEqual(report["status"], "REJECTED")
        self.assertEqual(report["validation_failures"], ["untouched_holdout"])
        self.assertEqual(report["walk_forward"]["oos_trade_count"], 21)

    def test_stage_b_thresholds_apply_after_stage_a(self):
        trades = [{"net_pnl_inr": 100 + i} for i in range(20)]
        self.assertFalse(qualify_strategy_stage_b(trades, stage_a_eligible=False)["stage_b_qualified"])
        self.assertFalse(qualify_strategy_stage_b(trades[:-1], stage_a_eligible=True)["stage_b_qualified"])
        self.assertTrue(qualify_strategy_stage_b(trades, stage_a_eligible=True)["stage_b_qualified"])
        trades[-1]["net_pnl_inr"] = -5000
        self.assertEqual(qualify_strategy_stage_b(trades, stage_a_eligible=True)["status"], "SUSPENDED")

    def test_current_costed_policy_is_binding_without_parameter_changes(self):
        for strategy in default_strategies():
            signal = Mock(underlying="NIFTY", option_side="CE", stop_loss_pct=strategy.stop_loss_pct,
                          target_rr=strategy.target_rr)
            for size in (30, 65):
                accepted = []
                for tick in range(2, 4501):
                    row = dict(side="CE", strike=1, ask=tick/20, bid=tick/20, ask_qty=size)
                    options, _ = _select_strikes_for_signal(signal, [row], 1, lot_size=size)
                    accepted.extend(options)
                self.assertTrue(accepted)
                self.assertTrue(all(Decimal(x["risk_screen"]["planned_loss_inr"]) <= 1500 for x in accepted))

    def test_read_timeout_retains_position_write_timeout_never_resends(self):
        broker = Mock()
        mgr = PaperExecutionManager(broker)
        rt = TradingRuntime(mode="paper", var_root=self.root, use_db=False, execution_manager=mgr,
                            fyers_client=FyersLiveClient(sdk_client=Feed()))
        pos = Mock(status="OPEN", option_symbol="TEST", units=1, instrument_token="123",
                   stop_price=Decimal("2"), target_price=Decimal("6"))
        mgr.active_position = pos
        broker.get_positions.return_value = [dict(instrumentToken="123", duration="MIS", qty=1)]
        broker.get_orders.side_effect = [TimeoutError("private"), dict(open=[], executed=[])]
        self.assertEqual(rt.monitor_position(NOW)["action"], "reconciliation_retry_pending")
        self.assertIs(mgr.active_position, pos)
        self.assertFalse(rt.state.crash_uncertain)
        broker.place_order.side_effect = TimeoutError("private")
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            rt.monitor_position(NOW)
        self.assertEqual(pos.status, "EXIT_UNCERTAIN")
        self.assertTrue(rt.state.crash_uncertain)
        rt.monitor_position(NOW)
        broker.place_order.assert_called_once()
        with self.assertRaises(ValueError):
            rt.clear_crash_and_intervention()

    def test_restart_after_completed_poll_does_not_record_duplicate_minute(self):
        client = FyersLiveClient(sdk_client=Feed(), snapshot_dir=self.root / "live",
                                 rate_limiter=RateLimiter(per_second=100))
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            for _ in range(2):
                rt = TradingRuntime(var_root=self.root, fyers_client=client, use_db=False)
                rt.advance_session(NOW)
                self.assertEqual(len(rt.state.decision_log), 1)
        self.assertEqual(len(list((self.root / "live").glob("paired_*.json"))), 1)

    def test_provisional_close_recovers_once_without_second_backup(self):
        broker = Mock()
        broker.get_orders.side_effect = [TimeoutError("private"), dict(open=[], executed=[])]
        broker.get_positions.return_value = []
        rt = TradingRuntime(mode="paper", var_root=self.root, use_db=False,
                            execution_manager=PaperExecutionManager(broker))
        close = NOW.replace(hour=15, minute=31)
        first = rt.advance_session(close, create_backup=False)
        self.assertEqual(first["report_status"], "PROVISIONAL_RECONCILIATION_INCOMPLETE")
        final = rt.advance_session(close + timedelta(minutes=1))
        self.assertEqual(final["report_status"], "FINAL_RECONCILED")
        self.assertIsNone(rt.advance_session(close + timedelta(minutes=2)))
        broker.place_order.assert_not_called()

    def test_backup_preserves_pause_and_refuses_overwriting_evidence(self):
        rt = TradingRuntime(var_root=self.root, use_db=False)
        rt.pause()
        backup = self.root / "bundle"
        report = backup_full_system(self.root, backup)
        restored = self.root / "restored"
        verify_and_restore_backup(backup, report["backup_sha256"], restored)
        reboot = TradingRuntime(var_root=restored, use_db=False)
        reboot.detect_uncertain_restart()
        self.assertTrue(reboot.state.paused)
        reboot.resume()
        with self.assertRaisesRegex(ValueError, "Existing data"):
            verify_and_restore_backup(backup, report["backup_sha256"], restored)

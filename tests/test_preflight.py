"""Read-only preflight lifecycle. All provider responses and clocks are local fixtures."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from trading.archive import digest
from trading.contracts import MASTER_URL, inventory, session_contracts
from trading.dashboard import DashboardState, _wait_for_cycle
from trading.execution import PaperExecutionManager
from trading.history import SYMBOLS
from trading.live_data import FyersLiveClient, RateLimiter
from trading.runtime import TradingRuntime
from test_session_integration import Feed, NOW, OPEN


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.master = {f"NSE:{name}TEST{side}": dict(strike=11, expiry="2026-03-10", lot_size=1, fy_token="999",
                                                     master_sha256="a" * 64)
                       for name in SYMBOLS for side in ("CE", "PE")}
        self.load_master = self.enterContext(patch("trading.runtime.session_contracts", return_value=self.master))
        self.clock = self.enterContext(patch("trading.live_data.datetime", wraps=datetime))
        self.clock.now.return_value = NOW
        self.broker = Mock()
        self.broker.get_orders.return_value = dict(open=[], executed=[])
        self.broker.get_positions.return_value = []
        self.broker.instrument_tokens.return_value = {k: str(i + 1) for i, k in enumerate(self.master)}
        self.client = FyersLiveClient(sdk_client=Feed(), snapshot_dir=self.root / "live",
                                      rate_limiter=RateLimiter(per_second=100))
        self.client._managed = True
        self.client.refresh_credentials = Mock(return_value=False)
        self.runtime = TradingRuntime(mode="paper", var_root=self.root, use_db=False, fyers_client=self.client,
                                      execution_manager=PaperExecutionManager(self.broker))
        self.addCleanup(self.runtime._master_worker.shutdown)
        self.addCleanup(self.runtime._paper_worker.shutdown)
        self.dashboard = DashboardState(self.runtime)

    def tearDown(self):
        self.broker.place_order.assert_not_called()
        self.broker.cancel_orders.assert_not_called()

    def test_master_reload_with_tracked_position_during_emergency(self):
        rt = self.runtime
        rt.state.emergency_stop = True
        rt.exec_mgr.active_position = Mock()
        with patch.object(rt, "poll_live_tick"), patch.object(rt, "monitor_position"):
            rt.advance_session(NOW)
            if rt._master_read is not None:
                rt._master_read.result(timeout=3)
            rt.advance_session(NOW)
        self.assertEqual(rt.contracts, self.master)
        self.assertTrue(rt.state.emergency_stop)
        self.assertFalse(rt.state.pre_market_passed)

    def test_delayed_master_then_success_during_idle_budget(self):
        rt = self.runtime
        now = OPEN.replace(minute=0, second=3)
        release = Event()
        self.addCleanup(release.set)
        self.load_master.side_effect = lambda *_: self.master if release.wait(4) else {}
        rt.advance_session(now)
        self.assertEqual(rt.state.pre_market_checks["master"], "checking")
        self.assertEqual(rt.state.pre_market_checks["account"], "deferred")
        self.assertFalse(rt.state.pre_market_passed)
        self.assertFalse(rt.state.errors)
        self.broker.get_orders.assert_not_called()
        release.set()
        with patch("trading.runtime.datetime", wraps=datetime) as timer, patch("trading.dashboard.time.sleep"):
            timer.now.return_value = now + timedelta(seconds=4)
            _wait_for_cycle(rt, 2)
        self.assertTrue(rt.state.pre_market_passed, rt.state.pre_market_blockers)
        self.assertFalse(rt.state.pre_market_blockers)
        self.assertEqual(self.client.rate_limiter.status()["daily_requests_used"], 1)
        self.broker.get_orders.assert_called_once()
        self.broker.get_positions.assert_called_once()
        self.broker.instrument_tokens.assert_called_once_with(self.master)
        saved = json.loads(rt.state_file.read_text())
        checks = saved["state"]["pre_market_checks"]
        self.assertEqual(checks["reconciliation"], "verified")
        self.assertEqual(checks["mapped_contracts"], 4)
        self.assertEqual(len(checks["account_evidence_sha256"]), 64)
        self.assertEqual(len(checks["mapping_sha256"]), 64)
        self.assertEqual([e["checks"]["status"] for e in saved["operational_events"]
                          if e["kind"] == "preflight"][-1], "passed")
        self.assertFalse(DashboardState(rt).overview()["paper_ready"])
        reboot = TradingRuntime(var_root=self.root, use_db=False)
        reboot.detect_uncertain_restart()
        self.assertFalse(reboot.state.pre_market_passed)
        self.assertFalse(reboot.instrument_tokens)
        self.assertTrue(any(e["kind"] == "preflight" for e in reboot.state.operational_events))

    def test_failed_master_is_specific_and_retry_recovers(self):
        rt = self.runtime
        self.load_master.side_effect = [OSError("private detail"), self.master]
        failed = rt.run_pre_market(NOW)
        self.assertEqual(failed["checks"]["master"], "failed")
        self.assertFalse(failed["ready"])
        self.assertIn("OSError", failed["blockers"][0])
        self.assertNotIn("private", rt.state_file.read_text())
        self.broker.instrument_tokens.assert_not_called()
        self.assertTrue(rt.run_pre_market(NOW + timedelta(minutes=1))["ready"])
        self.assertTrue(rt.state.errors)
        self.assertFalse(rt.state.pre_market_blockers)

    def test_reconciliation_failure_is_distinct_from_healthy_probe(self):
        self.broker.get_positions.return_value = [dict(qty=1)]
        result = self.runtime.run_pre_market(NOW)
        self.assertEqual(result["checks"]["account"], "connected")
        self.assertEqual(result["checks"]["reconciliation"], "failed")
        self.assertFalse(result["connectivity"]["ready_for_paper"])
        self.assertFalse(result["ready"])
        self.assertTrue(self.runtime.state.crash_uncertain)

    def test_stale_worker_cannot_restore_readiness_after_outage(self):
        rt = self.runtime
        rt.contracts = self.master
        start, release = Event(), Event()
        self.addCleanup(release.set)

        def mapping(_):
            start.set()
            release.wait(4)
            return self.broker.instrument_tokens.return_value

        self.broker.instrument_tokens.side_effect = mapping
        rt.run_pre_market(NOW, background=True)
        self.assertTrue(start.wait(2))
        old = rt._paper_read
        snapshot = rt.run_pre_market(NOW, background=True)
        self.assertEqual(snapshot["checks"]["operation"], "instruments")
        self.assertEqual(snapshot["checks"]["account"], "read")
        self.broker.get_orders.side_effect = TimeoutError("private")
        with patch("trading.live_data.time.sleep"):
            self.dashboard.refresh_connectivity(reload_env=False)
        release.set()
        old.result(timeout=2)
        self.assertFalse(rt.resume_preflight(old, NOW))
        self.assertFalse(rt.instrument_tokens)
        self.assertFalse(rt.state.pre_market_passed)
        self.broker.get_orders.side_effect = None
        self.assertTrue(rt.run_pre_market(NOW)["ready"])

    def test_recovery_reconciles_again_without_losing_books_or_reusing_authority(self):
        rt = self.runtime
        self.assertTrue(rt.run_pre_market(NOW)["ready"])
        self.broker.get_positions.side_effect = TimeoutError("private")
        with patch("trading.live_data.time.sleep"):
            self.dashboard.refresh_connectivity(reload_env=False)
            tick = rt.advance_session(NOW)
        self.assertIn("pre_market_checks_required", tick["blockers"])
        self.assertEqual(tick["research"]["status"], "evaluated")
        self.assertIsNone(tick["observation_attempt"]["failure"])
        self.assertTrue(rt.instrument_tokens)
        if rt._paper_read:
            rt._paper_read.result(timeout=3)
            rt.resume_preflight(rt._paper_read, NOW)
        self.assertEqual(rt.state.pre_market_checks["operation"], "positions")
        self.broker.get_positions.side_effect = None
        later = NOW + timedelta(minutes=1)
        self.clock.now.return_value = later
        self.dashboard.refresh_connectivity(reload_env=False)
        self.assertFalse(rt.state.pre_market_passed)
        self.client._sdk.rows.append([int(OPEN.timestamp()) + 93 * 60, 10, 12, 9, 11, 0])
        rt.advance_session(later)
        if rt._paper_read:
            rt._paper_read.result(timeout=2)
            rt.resume_preflight(rt._paper_read, later)
        self.assertTrue(rt.state.pre_market_passed, rt.state.pre_market_blockers)
        self.assertEqual(rt.state.pre_market_checks["reconciliation"], "verified")
        self.assertEqual(len(list((self.root / "live").glob("paired_*.json"))), 2)
        self.broker.instrument_tokens.assert_called_once()
        self.assertFalse(self.dashboard.overview()["paper_ready"])

    def test_session_rollover_cannot_use_yesterday_mapping(self):
        rt = self.runtime
        self.assertTrue(rt.run_pre_market(NOW)["ready"])
        today = NOW + timedelta(days=1)
        self.load_master.side_effect = OSError()
        result = rt.run_pre_market(today)
        self.assertFalse(result["ready"])
        self.assertFalse(rt.instrument_tokens)
        self.assertFalse(rt.contracts)
        self.assertEqual(rt.state.active_session, today.date().isoformat())
        self.load_master.side_effect = None
        self.load_master.return_value = {k: v | dict(master_sha256="b" * 64) for k, v in self.master.items()}
        self.assertTrue(rt.run_pre_market(today)["ready"])
        self.assertEqual(self.broker.instrument_tokens.call_count, 2)
        self.assertEqual(rt.state.pre_market_checks["master_sha256"], "b" * 64)

    def test_master_selection_uses_ist_date_and_point_in_time(self):
        raw = Path(__file__).with_name("fixtures").joinpath("fyers_nse_fo_excerpt.csv").read_bytes()
        stamp = datetime.fromisoformat("2026-12-15T19:00:00+00:00")
        data = json.dumps(dict(source=MASTER_URL, quality="observed", received_utc=stamp.isoformat(),
                               raw_sha256=digest(raw), inventory=inventory(raw))).encode()
        folder = self.root / digest(data)
        folder.mkdir()
        (folder / "manifest.json").write_bytes(data)
        (folder / "NSE_FO.csv").write_bytes(raw)
        with patch("trading.contracts.fetch_contracts", side_effect=AssertionError):
            self.assertEqual(len(session_contracts(self.root, stamp.date() + timedelta(days=1), as_of=stamp)), 4)
            later = json.loads(data)
            later["received_utc"] = (stamp + timedelta(minutes=1)).isoformat()
            recent = json.dumps(later).encode()
            second = self.root / digest(recent)
            second.mkdir()
            (second / "manifest.json").write_bytes(recent)
            (second / "NSE_FO.csv").write_bytes(raw)
            verified = session_contracts(self.root, stamp.date() + timedelta(days=1), as_of=stamp)
            self.assertEqual({s["master_sha256"] for s in verified.values()}, {folder.name})
            with self.assertRaises(ValueError):
                session_contracts(self.root, stamp.date() + timedelta(days=1), as_of=stamp - timedelta(seconds=1))
            with self.assertRaises(ValueError):
                session_contracts(self.root, stamp.date() + timedelta(days=1), as_of=stamp.replace(tzinfo=None))
            with self.assertRaises(ValueError):
                session_contracts(self.root, stamp.date(), capture_id=folder.name)
            with self.assertRaises(ValueError):
                session_contracts(self.root, stamp.date() + timedelta(days=1), capture_id=folder.name,
                                  as_of=stamp - timedelta(seconds=1))


"""Operational boundary tests. Protocol fixtures are isolated from genuine research data."""

import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
import ssl
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from trading.__main__ import main
from trading.archive import json_digest
from trading.costs import policy_fingerprint
from trading.config import load_project_env, save_verified_pair
from trading.dashboard import DashboardState, serve_dashboard
from trading.execution import MegaBullClient, MegaBullExecutionError, PaperExecutionManager
from trading.history import IST, SYMBOLS
from trading.indicators import aggregate_bars
from trading.live_data import FyersLiveClient, LiveDataError, RateLimiter, _FyersDataAdapter
from trading.opportunity import score_opportunities
from trading.runtime import TradingRuntime, session_owner
from trading.session_evidence import load_observations, session_coverage
from trading.shadow_research import research_tick
from trading.validation import qualify_strategy_stage_a
from trading.strategies import MeanReversionExhaustion
from trading.telegram import TelegramService


OPEN = datetime(2026, 3, 9, 9, 15, tzinfo=IST)
NOW = OPEN + timedelta(minutes=92, seconds=5)


class Feed:
    """Response shape fixture, never used to measure performance."""
    def __init__(self):
        self.rows = [[int(OPEN.timestamp()) + i * 60, 10, 12, 9, 11, 0] for i in range(93)]

    def history(self, data):
        return {"s": "ok", "candles": self.rows}

    def quotes(self, data):
        return {"s": "ok", "d": [{"n": SYMBOLS["NIFTY"], "v": {"lp": 999}}]}

    def optionchain(self, data):
        name = next(name for name, symbol in SYMBOLS.items() if symbol == data["symbol"])
        return {"s": "ok", "data": {"optionsChain": [
            {"symbol": "NSE:" + name + "TEST" + side, "option_type": side, "strike_price": 11, "fyToken": "999"}
            for side in ("CE", "PE")]}}

    def depth(self, data):
        return {"s": "ok", "d": {data["symbol"]: {
            "bids": [{"price": 1, "volume": 100}], "ask": [{"price": 1.05, "volume": 100}]}}}


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.feed = Feed()
        self.client = FyersLiveClient(sdk_client=self.feed, snapshot_dir=self.root / "live",
                                      rate_limiter=RateLimiter(per_second=100))
        self.rt = TradingRuntime(var_root=self.root, fyers_client=self.client, use_db=False)

    def test_completed_warmup_partial_bucket_and_duplicate_poll(self):
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW.astimezone(timezone.utc)
            with patch("trading.runtime.score_opportunities", wraps=score_opportunities) as score:
                self.rt.advance_session(NOW)
                self.rt.advance_session(NOW + timedelta(seconds=2))
                self.assertTrue(score.call_args.kwargs["strategies"])
            self.assertEqual(self.rt.state.consecutive_data_failures, 0, self.rt.state.errors)
            self.assertEqual(len(self.rt.nifty_bars), 92)
            self.assertEqual(self.rt.nifty_bars[-1].high, 12)
            self.assertEqual(self.rt.nifty_bars[-1].close, 11)
            self.assertEqual(len(list((self.root / "live").glob("paired_*"))), 1)
            self.assertEqual(self.rt.latest_option_chains["NIFTY"]["contracts"][0]["ask_qty"], 100)
            self.assertEqual(len(aggregate_bars(self.rt.nifty_bars[1:], 30)), 2)
            self.assertEqual(aggregate_bars(self.rt.nifty_bars[1:], 30)[0].start_utc, OPEN + timedelta(minutes=30))
            self.feed.rows.pop(10)
            tick = self.rt.poll_live_tick(NOW)
            self.assertIn("live_evidence_missing_or_stale", tick["blockers"])
            self.assertFalse(self.rt.latest_option_chains)
            self.feed.rows.insert(10, self.feed.rows[10])
            with self.assertRaises(ValueError):
                self.client.completed_bars("BANKNIFTY", NOW)
            self.feed.rows = self.feed.rows[:9]
            with self.assertRaises(LiveDataError):
                self.client.completed_bars("NIFTY", NOW)

    def test_stale_chain_rejected_and_shadow_never_submits(self):
        self.rt.exec_mgr = PaperExecutionManager(Mock())
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW - timedelta(minutes=1)
            self.assertIn("live_evidence_missing_or_stale", self.rt.poll_live_tick(NOW)["blockers"])
        with patch("trading.runtime.score_opportunities", return_value={
                "decision": "TRADE CANDIDATE", "selected_opportunity": {}, "blockers": []}):
            tick = self.rt.step_market_tick(at=NOW)
            self.assertEqual(tick["execution"]["status"], "SHADOW_ONLY_NO_ORDER")
        self.rt.exec_mgr.client.place_order.assert_not_called()
        self.rt.emergency_shutdown()
        self.rt.exec_mgr.client.cancel_orders.assert_not_called()

    def test_preflight_failure_preserves_square_off_and_no_duplicate_exit(self):
        broker = Mock()
        broker.get_orders.return_value = {"open": [], "executed": []}
        broker.get_positions.return_value = [{"instrumentToken": "123", "duration": "MIS", "qty": 1}]
        broker.place_order.return_value = {"id": 405}
        mgr = PaperExecutionManager(broker)
        self.rt.exec_mgr = mgr
        self.rt.state.mode = "paper"
        self.rt.fyers = None
        mgr.active_position = Mock(status="OPEN", option_symbol="TEST", units=1, instrument_token="123", planned_loss_inr=100)
        self.rt.pause()
        tick = self.rt.advance_session(NOW)
        self.assertIn("pre_market_checks_required", tick["blockers"])
        self.assertIn("runtime_paused", tick["blockers"])
        self.assertIn("no_verified_paper_strategies", tick["blockers"])
        broker.place_order.assert_not_called()
        self.rt.emergency_shutdown()
        end = OPEN.replace(hour=15)
        self.rt.advance_session(end)
        self.rt.advance_session(end + timedelta(seconds=1))
        self.assertEqual(broker.place_order.call_count, 1)
        self.assertEqual(broker.place_order.call_args.kwargs["side"], "SELL")
        self.assertEqual(broker.place_order.call_args.kwargs["order_type"], "MKT")
        self.assertTrue(broker.get_positions.called)

    def test_closed_once_holiday_and_new_session(self):
        weekend = OPEN - timedelta(days=1)
        self.assertIsNone(self.rt.advance_session(weekend))
        self.assertEqual(self.rt.state.last_phase, "non_trading_day")
        self.assertIsNone(self.rt.advance_session(OPEN - timedelta(minutes=8)))
        self.assertTrue(self.rt.state.pre_market_passed)
        end = OPEN.replace(hour=15, minute=30)
        self.rt.on_eod_report = Mock()
        report = self.rt.advance_session(end)
        self.assertTrue(report["backup"]["backup_sha256"])
        self.assertTrue((self.root / "daily_report_2026-03-09.json").is_file())
        self.assertIsNone(self.rt.advance_session(end + timedelta(seconds=60)))
        self.rt.on_eod_report.assert_called_once()
        reboot = TradingRuntime(var_root=self.root, use_db=False)
        self.assertIsNone(reboot.advance_session(end + timedelta(minutes=2)))
        reboot.advance_session(OPEN + timedelta(days=1, minutes=-2))
        self.assertFalse(reboot.state.post_market_done)
        self.assertFalse(reboot.state.pre_market_passed)

    def test_credential_rotation_and_stale_inheritance(self):
        target = self.root / ".env"
        target.write_text("PGDATABASE=keep\nFYERS_APP_ID=old\nFYERS_ACCESS_TOKEN=stale\n")
        save_verified_pair(target, "new-id", "new-token")
        env = {"PGDATABASE": "explicit", "FYERS_APP_ID": "old", "FYERS_ACCESS_TOKEN": "stale"}
        load_project_env(target, environ=env)
        self.assertEqual(env["FYERS_ACCESS_TOKEN"], "new-token")
        self.assertEqual(env["PGDATABASE"], "explicit")
        self.assertIn("PGDATABASE=keep", target.read_text())
        with patch.dict(os.environ, {"FYERS_APP_ID": "old", "FYERS_ACCESS_TOKEN": "old"}):
            client = FyersLiveClient()
            limiter = client.rate_limiter
            with patch("trading.live_data.fyers_credentials", return_value=("new-id", "new-token")):
                self.assertTrue(client.refresh_credentials())
                self.assertFalse(client.refresh_credentials())
                self.assertIs(limiter, client.rate_limiter)
        target.write_text("FYERS_APP_ID=new-id\n")
        load_project_env(target, environ=env)
        self.assertNotIn("FYERS_ACCESS_TOKEN", env)

    def test_registry_replay_identity_and_tampering(self):
        s = self.rt.strategies[0]
        evidence = {"sessions": ["fixture"]}
        from trading.session_evidence import ASSESSMENT_VERSION
        from dataclasses import asdict
        from trading.validation import DEFAULT_CRITERIA
        report = dict(strategy_id=s.strategy_id, strategy_version=s.version, parameters=s.parameters,
                      criteria=asdict(DEFAULT_CRITERIA), policy_sha256=policy_fingerprint(), assessment_version=ASSESSMENT_VERSION,
                      checks={"observed_option_data": True}, stage_a_eligible=True, status="STAGE_A_ELIGIBLE",
                      data_fidelity="observed_option_series", lifecycle_state="paper_entry_eligible",
                      evidence=evidence)
        report["qualification_sha256"] = json_digest(report)
        row = ("paper_entry_eligible", s.parameters, report["qualification_sha256"], report)
        with patch.object(self.rt, "_registry_rows", return_value={(s.strategy_id, s.version): row}), \
                patch("trading.runtime.load_observations", return_value=([Mock()], [Mock()], {"test": {}}, evidence, {})), \
                patch("trading.runtime.assess", return_value=report):
            self.rt.load_qualifications()
            self.assertIn(s.strategy_id, self.rt.qualified_strategy_ids)
            report["checks"]["observed_option_data"] = False
            self.rt.load_qualifications()
            self.assertFalse(self.rt.qualified_strategy_ids)
        with self.assertRaises(ValueError):
            self.rt.register_qualified_strategy(report)

    def test_regular_grid_includes_open_candle_and_square_off_receipt(self):
        self.assertIsNone(self.rt.advance_session(OPEN + timedelta(seconds=3)))
        self.assertEqual(self.rt.state.consecutive_data_failures, 0)
        self.assertFalse(self.rt.state.decision_log)
        candles = {OPEN + timedelta(minutes=i) for i in range(360)}
        full = session_coverage(OPEN.date(), candles)
        self.assertTrue(full["complete"])
        self.assertEqual(full["expected_minutes"], 360)
        candles.difference_update([OPEN, OPEN + timedelta(minutes=359)])
        candles.add(OPEN + timedelta(minutes=360))
        missing = session_coverage(OPEN.date(), candles)
        self.assertFalse(missing["complete"])
        self.assertEqual(missing["missing_receipt_minutes_ist"], [["09:16", "09:16"], ["15:15", "15:15"]])

    def test_fyers_data_adapter_verifies_host_and_certificate(self):
        adapter = _FyersDataAdapter()
        self.addCleanup(adapter.close)
        context = adapter.poolmanager.connection_pool_kw["ssl_context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_follow_up_depth_is_exit_only_after_atm_moves(self):
        symbol = "NSE:NIFTYOLDCE"
        rt = self.rt
        rt.contracts[symbol] = dict(strike=10, expiry="2026-03-10", fy_token="999", master_sha256="fixture", lot_size=1)
        study = dict(symbol=symbol, last_minute=NOW.replace(second=0).isoformat(), fy_token="999",
                     master_sha256="fixture", units=1, ask="0.5", stop="0.4", target="1")
        rt._research_pending["test"] = study
        later = NOW + timedelta(minutes=1)
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = later
            chains = {name: self.client.executable_chain(name, 11) for name in SYMBOLS}
            for chain in chains.values():
                for q in chain["contracts"]:
                    q.update(master_sha256="fixture", lot_size=1, expiry="2026-03-10")
            rt._follow_research_depth(chains, later)
            self.assertEqual(chains["NIFTY"]["exit_marks"][0]["symbol"], symbol)
            self.assertNotIn(symbol, [q["symbol"] for q in chains["NIFTY"]["contracts"]])
            outcome, = research_tick(later, {}, [], chains, rt._research_pending)["outcomes"]
            self.assertEqual(outcome["outcome"], "target")
            self.assertEqual(outcome["exit_bid"], "1")

    def test_minute_boundary_records_only_a_fresh_retry(self):
        rt = self.rt
        initial = NOW.replace(second=58).astimezone(timezone.utc)
        later = initial + timedelta(seconds=6)
        with (patch("trading.runtime.datetime", wraps=datetime) as runtime_clock,
              patch("trading.live_data.datetime", wraps=datetime) as data_clock):
            runtime_clock.now.side_effect = [initial, initial, later, later, later]
            data_clock.now.return_value = initial
            tick = rt.poll_live_tick()
            self.assertIn("live_evidence_missing_or_stale", tick["blockers"])
            self.assertIsNone(rt.last_poll_minute)
            self.assertEqual(list(self.client.snapshot_dir.glob("paired_*")), [])
            self.feed.rows.append([int(OPEN.timestamp()) + 93 * 60, 10, 12, 9, 11, 0])
            runtime_clock.now.side_effect = None
            runtime_clock.now.return_value = data_clock.now.return_value = later
            rt.poll_live_tick()
            pair, = self.client.snapshot_dir.glob("paired_*")
            payload = json.loads(pair.read_bytes())["payload"]
            self.assertEqual(datetime.fromisoformat(payload["as_of"]), later)
            self.assertEqual(payload["candles"]["NIFTY"][0], int(later.replace(second=0).timestamp()) - 60)

    def test_transient_failure_retries_once_and_keeps_both_attempts(self):
        original = self.feed.history
        self.feed.history = Mock(side_effect=[{"s": "error", "code": -99}, original({}), original({})])
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            failed = self.rt.advance_session(NOW)
            self.assertIn("code=-99", failed["observation_attempt"]["failure"])
            retry = NOW + timedelta(seconds=5)
            clock.now.return_value = retry
            self.assertIsNone(self.rt.advance_session(retry)["observation_attempt"]["failure"])
            self.assertIsNone(self.rt.advance_session(retry + timedelta(seconds=1)))
            self.assertEqual(len(self.rt.state.decision_log), 2)
            self.assertEqual(len(list(self.client.snapshot_dir.glob("paired_*.json"))), 1)
            self.feed.history.side_effect = None
            self.feed.history.return_value = {"s": "error", "code": -99}
            for i in range(3):
                self.rt.advance_session(retry + timedelta(minutes=1, seconds=i))
            self.assertEqual(len(self.rt.state.decision_log), 4)

    def test_dashboard_automatically_reassesses_at_square_off(self):
        from threading import current_thread
        from concurrent.futures import ThreadPoolExecutor

        day = OPEN.date().isoformat()
        minutes = iter([NOW, NOW + timedelta(minutes=1), OPEN.replace(hour=15, minute=15),
                        OPEN.replace(hour=15, minute=16)])
        calls = []
        def advance(rt):
            rt.state.active_session = day
            rt.last_poll_minute = next(minutes).astimezone(timezone.utc)
        def assess(rt, strategies, *, changed_only):
            rt._registry_retry = False
            calls.append((rt.last_poll_minute.astimezone(IST).strftime("%H:%M"), changed_only, current_thread().name))
        workers = []
        def worker(**options):
            executor = ThreadPoolExecutor(**options)
            if options["thread_name_prefix"] == "stage-a-assessment":
                workers.append(executor)
            return executor
        def finish_cycle(delay):
            workers[0].submit(lambda: None).result(timeout=2)
        with (patch.dict(os.environ, PGDATABASE="fixture", MEGABULL_API_KEY="", TELEGRAM_ENABLED="false"),
              patch("trading.dashboard.ThreadPoolExecutor", side_effect=worker),
              patch("trading.dashboard.time.sleep", side_effect=finish_cycle),
              patch.object(TradingRuntime, "advance_session", autospec=True, side_effect=advance),
              patch.object(TradingRuntime, "load_qualifications"),
              patch.object(TradingRuntime, "qualify", autospec=True, side_effect=assess),
              patch.object(DashboardState, "refresh_connectivity"),
              patch.object(TelegramService, "start", return_value=False)):
            serve_dashboard(var_root=self.root, port=0, open_browser=False, ticks=4)
        self.assertEqual([(minute, changed) for minute, changed, _ in calls], [("10:47", True), ("15:15", True)])
        self.assertTrue(all(thread.startswith("stage-a-assessment") for _, _, thread in calls))

    def test_research_selections_are_independent_of_paper_authorization(self):
        rt = self.rt
        rt.state.mode = "paper"
        rt.exec_mgr = PaperExecutionManager(Mock())
        rt.contracts = {"NSE:" + name + "TEST" + side: dict(strike=11, expiry="2026-03-10", lot_size=1,
                        fy_token="999", master_sha256="fixture") for name in SYMBOLS for side in ("CE", "PE")}
        symbol = "NSE:NIFTYTESTCE"
        candidate = dict(selected_opportunity=dict(option_symbol=symbol, underlying="NIFTY", planned_loss_inr="1", entry_ask="1.05", stop_bid="0.80",
                                                   target_bid="2", lots=1, lot_size=1),
                         signals_considered=[{"side": "CE"}], blockers=[], rejected_alternatives=[])
        with (patch("trading.live_data.datetime", wraps=datetime) as clock,
              patch("trading.shadow_research.score_opportunities", return_value=candidate) as score):
            clock.now.return_value = NOW
            tick = rt.poll_live_tick(NOW)
            self.assertEqual(score.call_count, len(rt.strategies))
            self.assertIn("no_verified_paper_strategies", tick["blockers"])
            self.assertIsNone(tick["execution"])
            self.assertEqual(tick["research"]["strategies"][0]["selected"]["option_symbol"], symbol)
            later = NOW + timedelta(minutes=1)
            for chain in rt.latest_option_chains.values():
                for q in chain["contracts"]:
                    q.update(observed_at_utc=later.isoformat(), bid=2.1, ask=2.2)
            result = research_tick(later, rt.latest_intel, [], rt.latest_option_chains, rt._research_pending)
            self.assertEqual(len(result["outcomes"]), len(rt.strategies))
            self.assertTrue(all(o["outcome"] == "target" and o["gross_change_inr"] == "1.05" for o in result["outcomes"]))
            rt.exec_mgr.client.place_order.assert_not_called()

    def test_empty_simulation_and_reassessment_freeze(self):
        strategy = MeanReversionExhaustion()
        report = qualify_strategy_stage_a(strategy, [], [])
        self.assertFalse(report["checks"]["drawdown_limit"])
        self.assertFalse(report["checks"]["parameter_sensitivity"])
        self.assertEqual(report["sensitivity"]["status"], "INSUFFICIENT DATA")
        self.assertEqual([v["parameters"]["rsi_oversold"] for v in report["sensitivity"]["variants"]], [28, 26, 30])
        self.assertEqual(strategy.rsi_oversold, 28)
        rt = self.rt
        rt.use_db = True
        observations = ([], [], {}, {"sha256": "new"}, {"sessions": []})
        from trading.session_evidence import ASSESSMENT_VERSION
        new = dict(assessment_version=ASSESSMENT_VERSION, policy_sha256=policy_fingerprint(), evidence=observations[3], coverage=observations[4],
                   stage_a_eligible=False, walk_forward={})
        key = (strategy.strategy_id, strategy.version)
        rows = {}
        with (patch.object(rt, "_registry_rows", return_value=rows),
              patch.object(rt, "_persist_strategy_qualification"),
              patch("trading.runtime.load_observations", return_value=observations),
              patch("trading.runtime.assess", return_value=new) as assessor):
            self.assertTrue(rt.qualify([strategy], changed_only=True))
            rows[key] = ("candidate", {}, None, new)
            self.assertFalse(rt.qualify([strategy], changed_only=True))
            rows[key] = ("candidate", {}, None, {"holdout_reserved": True})
            self.assertFalse(rt.qualify([strategy], changed_only=True))
            rows[key] = ("candidate", {}, None, {"walk_forward": {"holdout_sessions": ["sealed"]}})
            rt.qualify([strategy], changed_only=True)
            assessor.assert_called_once()

    def test_outage_persists_across_restart_and_reconciles_to_eod(self):
        rt = self.rt
        rt.state.mode = "paper"
        rt.state.active_session = OPEN.date().isoformat()
        t = OPEN.replace(hour=14, minute=50, second=21)
        def sample(when, ok):
            return {"checked_utc": when.isoformat(), "megabull": {"status": "connected" if ok else "unreachable",
                                                                 "connected": ok}}
        rt.record_connectivity(sample(t - timedelta(minutes=1), True))
        rt.record_connectivity(sample(t, False))
        self.assertEqual(rt.record_connectivity(sample(t + timedelta(seconds=8), False)), [])
        reboot = TradingRuntime(mode="paper", var_root=self.root, use_db=False)
        reboot.detect_uncertain_restart()
        recovery = sample(t + timedelta(seconds=45), True)
        event, = reboot.record_connectivity(recovery)
        self.assertEqual(event["downtime_seconds"], 45)
        self.assertFalse(reboot.record_connectivity(recovery))
        out = reboot.run_post_market(OPEN.replace(hour=15, minute=30), create_backup=False)
        self.assertEqual(out["operational_performance"]["recorded_downtime_seconds"], 45)
        self.assertEqual(out["operational_performance"]["connection_failures"], 1)
        self.assertEqual(out["provider_operations"]["provider_entry_block_seconds"], 45)
        self.assertFalse(out["provider_operations"]["open_outages"])

    def test_receipt_alignment_and_incomplete_session_exclusion(self):
        spec = {"strike": 11, "fy_token": "999", "lot_size": 1, "expiry": "2026-03-10",
                "master_sha256": "fixture"}
        master = {"NSE:" + name + "TEST" + side: spec for name in SYMBOLS for side in ("CE", "PE")}
        with (patch("trading.live_data.datetime", wraps=datetime) as clock,
              patch("trading.session_evidence.session_contracts", return_value=master),
              patch("trading.session_evidence.DEFAULT_SQUARE_OFF", OPEN.replace(minute=17).time())):
            # Short protocol grid exercises the reader only. No evaluator or registry is involved.
            self.rt.contracts = master
            clock.now.return_value = OPEN + timedelta(minutes=1, seconds=5)
            self.rt.poll_live_tick(clock.now.return_value)
            self.assertFalse(load_observations(self.client.snapshot_dir)[2])
            clock.now.return_value = OPEN + timedelta(minutes=2, seconds=7)
            self.rt.poll_live_tick(clock.now.return_value)
            n, b, series, evidence, coverage = load_observations(self.client.snapshot_dir)
            self.assertEqual(coverage["valid_paired_minutes"], 2)
            self.assertEqual(evidence["sessions"], ["2026-03-09"])
            self.assertEqual(n[-1].available_at_utc, clock.now.return_value)
            self.assertEqual(b[-1].available_at_utc, n[-1].available_at_utc)
            for quotes in series.values():
                self.assertEqual(set(quotes), {bar.available_at_utc for bar in n})
            path = next(self.client.snapshot_dir.glob("paired_*.json"))
            path.write_bytes(path.read_bytes() + b" ")
            self.assertFalse(load_observations(self.client.snapshot_dir)[2])

    def test_actionable_deficiency_shared_by_cli_and_dashboard(self):
        s = self.rt.strategies[0]
        self.client.snapshot_dir.mkdir()
        (self.client.snapshot_dir / "paired_tamper.json").write_text("{}")
        self.assertEqual(load_observations(self.client.snapshot_dir)[-1]["rejected_snapshots"], 1)
        dash = DashboardState(self.rt, archive_root=self.root / "history")
        with patch.object(dash, "_load_archived_bars", return_value=([], [])):
            q = dash.run_offline_research()["qualifications"][s.strategy_id]
        self.assertIn("observed_option_data", q["failed_checks"])
        self.assertIn("shadow", q["reason"])
        self.assertFalse(q["stage_a_eligible"])
        with (patch("trading.config.PROJECT_ROOT", self.root), patch.dict(os.environ, PGDATABASE=""),
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(main(["qualify-strategy", s.strategy_id, "--allow-bsm-proxy"]), 0)
        self.assertFalse(json.loads(output.getvalue())["stage_a_eligible"])

    def test_cli_continuous_default_and_owner_exclusion(self):
        with patch("trading.dashboard.serve_dashboard", return_value={}) as start, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["run-session", "--live"]), 0)
            self.assertIsNone(start.call_args.kwargs["ticks"])
        with session_owner(self.root):
            with self.assertRaisesRegex(ValueError, "Another trading session"):
                serve_dashboard(var_root=self.root, port=0, open_browser=False, ticks=1)
        with session_owner(self.root):
            pass

    def test_http_telegram_and_scheduler_use_one_runtime(self):
        from trading.dashboard import create_server
        observed = {}
        def capture(state, **kwargs):
            server = create_server(state, **kwargs)
            observed.update(state=state, address=f"http://127.0.0.1:{server.server_port}")
            return server
        def cycle(rt):
            self.assertIs(rt, observed["state"].runtime)
            self.assertIs(rt, observed["state"].telegram.dashboard_state.runtime)
            rt.state.last_heartbeat_utc = datetime.now(timezone.utc).isoformat()
            for action in ("pause", "resume", "emergency_stop"):
                req = Request(observed["address"] + "/api/controls", json.dumps({"action": action}).encode(),
                              {"Content-Type": "application/json"})
                with urlopen(req, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(rt.state.paused, action != "resume")
            self.assertTrue(rt.state.emergency_stop)
            with urlopen(observed["address"] + "/api/overview", timeout=3) as response:
                self.assertTrue(json.load(response)["heartbeat_fresh"])
            rt.state.last_heartbeat_utc = NOW.isoformat()
            self.assertFalse(observed["state"].overview()["heartbeat_fresh"])
        with patch.dict(os.environ, PGDATABASE="", MEGABULL_API_KEY="", TELEGRAM_ENABLED="false"), \
                patch("trading.dashboard.create_server", side_effect=capture), \
                patch("trading.dashboard.FyersLiveClient", return_value=self.client), \
                patch.object(TelegramService, "start"), patch.object(TradingRuntime, "advance_session", autospec=True, side_effect=cycle):
            result = serve_dashboard(var_root=self.root, port=0, ticks=1, open_browser=False)
        self.assertTrue(result["state"]["emergency_stop"])
        self.assertFalse(result["state"]["errors"], result["state"]["errors"])

    def test_real_scheduler_clock_and_telegram_controls(self):
        # Drive the actual owner loop across market boundaries without broker or bot traffic.
        times = iter([OPEN - timedelta(minutes=5), NOW, NOW + timedelta(minutes=1),
                      OPEN.replace(hour=15), OPEN.replace(hour=15, minute=30)])
        states = []
        def startup(tg, **kwargs):
            states.append(tg.dashboard_state)
        def next_cycle(_seconds=None):
            now = next(times)
            for clock in clocks:
                clock.now.return_value = now.astimezone(timezone.utc)
            if states and now == NOW:
                tg = states[0].telegram
                with patch("trading.telegram.secrets.token_hex", return_value="abc123"):
                    tg._dispatch_command("/pause", user_id=1, chat_id=1, now_ts=1)
                    tg._dispatch_command("/confirm ABC123", user_id=1, chat_id=1, now_ts=2)
            if states and now == NOW + timedelta(minutes=1):
                states[0].handle_control("resume", {})
                self.feed.rows.append([int(OPEN.timestamp()) + 93 * 60, 10, 12, 9, 11, 0])
        with (patch.dict(os.environ, PGDATABASE="", MEGABULL_API_KEY="", TELEGRAM_ENABLED="false"),
              patch("trading.dashboard.FyersLiveClient", return_value=self.client),
              patch("trading.dashboard.time.sleep", side_effect=next_cycle),
              patch("trading.dashboard.datetime", wraps=datetime) as dashboard_clock,
              patch("trading.live_data.datetime", wraps=datetime) as data_clock,
              patch("trading.runtime.datetime", wraps=datetime) as runtime_clock,
              patch.object(TelegramService, "start", autospec=True, side_effect=startup)):
            clocks = [runtime_clock, data_clock, dashboard_clock]
            next_cycle()
            result = serve_dashboard(var_root=self.root, port=0, ticks=5, open_browser=False)
        self.assertTrue(result["state"]["post_market_done"], result)
        decisions = states[0].runtime.state.decision_log
        self.assertEqual(len(decisions), 3)
        self.assertIn("runtime_paused", decisions[0]["blockers"])
        self.assertNotIn("runtime_paused", decisions[1]["blockers"])
        self.assertTrue(all(t["execution"] is None for t in decisions))
        self.assertEqual(len(states[0].runtime.state.daily_reports), 1)

    def test_paper_submission_defences_and_restart(self):
        # Isolate the order boundary. No strategy performance or real eligibility is inferred.
        rt = self.rt
        rt.state.mode = "paper"
        rt.exec_mgr = PaperExecutionManager(Mock())
        rt.exec_mgr.client.get_orders.return_value = {"open": [], "executed": []}
        rt.exec_mgr.client.get_positions.return_value = []
        rt.exec_mgr.submit_entry = Mock(return_value={"status": "SUBMITTED"})
        s = rt.strategies[0]
        sid = s.strategy_id
        sel = dict(strategy_id=sid, strategy_version=s.version, option_symbol="NSE:NIFTYTESTCE",
                   instrument_token="123", lot_size=1, strike=11, expiry="2026-03-10")
        rt.instrument_tokens[sel["option_symbol"]] = "123"
        rt.contracts[sel["option_symbol"]] = dict(lot_size=1, expiry=sel["expiry"], strike=11, fy_token="999")
        def candidate(**kwargs):
            return {"decision": "TRADE CANDIDATE", "selected_opportunity": sel, "blockers": []}
        with (patch("trading.live_data.datetime", wraps=datetime) as clock,
              patch("trading.runtime.score_opportunities", side_effect=candidate)):
            clock.now.return_value = NOW
            self.assertTrue(rt.run_pre_market(NOW)["ready"])
            self.assertEqual(rt.poll_live_tick(NOW)["decision"], "NO TRADE")
            rt.exec_mgr.submit_entry.assert_not_called()
            rt.qualified_strategy_ids.add(sid)
            rt._verified[sid] = "fixture"
            rt.qualification_reports[sid] = {"parameters": s.parameters, "policy_sha256": policy_fingerprint()}
            rt._registry_rows = Mock(return_value={(sid, s.version): (
                "paper_entry_eligible", s.parameters, "fixture", rt.qualification_reports[sid])})
            rt.state.pre_market_passed = False
            self.assertIn("pre_market_checks_required", rt.poll_live_tick(NOW)["blockers"])
            rt.exec_mgr.submit_entry.assert_not_called()
            rt.run_pre_market(NOW)
            tick = rt.poll_live_tick(NOW)
            self.assertIsNotNone(tick["execution"], (tick["blockers"], rt.state.errors))
            self.assertEqual(tick["execution"]["status"], "SUBMITTED")
            self.assertIn("duplicate_entry_minute", rt.poll_live_tick(NOW)["blockers"])
            rt.exec_mgr.submit_entry.assert_called_once()
            rt.emergency_shutdown()
            reboot = TradingRuntime(var_root=self.root, use_db=False)
            reboot.detect_uncertain_restart()
            self.assertTrue(reboot.state.emergency_stop)
            self.assertEqual(reboot.last_entry_minute, rt.last_entry_minute)
            with self.assertRaises(ValueError):
                reboot.resume()

    def test_broker_symbol_resolution_uses_only_documented_list(self):
        broker = MegaBullClient("fixture", transport=Mock(return_value=(200, json.dumps({
            "downloadUrl": "https://megabull-open.s3.us-east-1.amazonaws.com/Instrument-prod.csv"
        }).encode())))
        with patch("trading.execution.http.client.HTTPSConnection") as http:
            resp = http.return_value.getresponse.return_value
            resp.status = 200
            resp.read.return_value = b"tradingSymbol,instrumentName,instrumentToken\nNIFTY2631024300CE,NIFTY 10 MAR 24300 CE,123\n"
            resp.length = len(resp.read.return_value)
            symbol = "NSE:NIFTY2631024300CE"
            self.assertEqual(broker.instrument_tokens({symbol: dict(strike=24300, expiry="2026-03-10")}), {symbol: "123"})
            http.return_value.request.assert_called_once_with("GET", "/Instrument-prod.csv")

    def test_mode_switch_during_slow_mapping_preserves_collection_and_discards_stale_result(self):
        rt = self.rt
        broker = Mock()
        rt.exec_mgr = PaperExecutionManager(broker)
        broker.get_orders.return_value = {"open": [], "executed": []}
        broker.get_positions.return_value = []
        started, release = Event(), Event()
        def slow_read(contracts):
            started.set()
            if not release.wait(5):
                raise AssertionError("Market loop waited for the mapping worker")
            return {"NSE:NIFTYTESTCE": "123"}
        broker.instrument_tokens.side_effect = slow_read
        dash = DashboardState(rt)
        self.addCleanup(rt._paper_worker.shutdown)
        self.addCleanup(release.set)
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            rt.advance_session(NOW)
            self.assertTrue(rt.state.pre_market_passed)
            broker.get_orders.assert_not_called()
            rt.contracts["NSE:NIFTYTESTCE"] = dict(strike=11, expiry="2026-03-10", lot_size=1, fy_token="999")
            dash.handle_control("set_mode", {"mode": "paper"})
            self.assertIsNone(rt.advance_session(NOW))
            self.assertTrue(started.wait(2))
            future = rt._paper_read
            later = NOW + timedelta(minutes=1)
            self.feed.rows.append([int(OPEN.timestamp()) + 93 * 60, 10, 12, 9, 11, 0])
            clock.now.return_value = later
            tick = rt.advance_session(later)
            self.assertIn("pre_market_checks_required", tick["blockers"])
            self.assertFalse(future.done())
            self.assertEqual(len(list((self.root / "live").glob("paired_*"))), 2)
            dash.handle_control("set_mode", {"mode": "shadow"})
            rt.advance_session(later)
            self.assertTrue(rt.state.pre_market_passed)
            self.assertFalse(rt.state.pre_market_blockers)
            release.set()
            future.result(timeout=2)
            self.assertFalse(rt.instrument_tokens)
            broker.instrument_tokens.assert_called_once()
            broker.place_order.assert_not_called()

    def test_mapping_failure_history_and_explicit_recheck(self):
        rt = self.rt
        broker = Mock()
        rt.exec_mgr = PaperExecutionManager(broker)
        self.addCleanup(rt._paper_worker.shutdown)
        broker.get_orders.return_value = {"open": [], "executed": []}
        broker.get_positions.return_value = []
        ticker = "NSE:NIFTYTESTCE"
        rt.contracts[ticker] = dict(strike=11, expiry="2026-03-10", lot_size=1, fy_token="999")
        error = "MegaBull CSV /Instrument-default.csv returned HTTP 503. Three read attempts exhausted."
        broker.instrument_tokens.side_effect = [MegaBullExecutionError(error), {ticker: "123"}]
        dash = DashboardState(rt)
        dash.handle_control("set_mode", {"mode": "paper"})
        for _ in range(2):
            self.assertIn(error, rt.run_pre_market(NOW)["blockers"])
        broker.instrument_tokens.assert_called_once()
        dash.handle_control("refresh_connectivity", {})
        self.assertTrue(rt.run_pre_market(NOW)["ready"])
        ov = dash.overview()
        self.assertEqual(ov["pre_market_blockers"], [])
        self.assertTrue(any(error in message for message in ov["warnings"]))
        self.assertFalse(ov["paper_ready"])
        broker.place_order.assert_not_called()

    def test_executable_chain_samples_affordable_otm_and_multi_exit_tracking(self):
        class RichChainSDK:
            def optionchain(self, data=None):
                name = next(n for n, s in SYMBOLS.items() if s == data["symbol"])
                if name == "NIFTY":
                    rows = [
                        {"symbol": "NSE:NIFTY2631024000CE", "option_type": "CE", "strike_price": 24000, "bid": 100.0, "ask": 100.5, "fyToken": "101"},
                        {"symbol": "NSE:NIFTY2631024200CE", "option_type": "CE", "strike_price": 24200, "bid": 23.0, "ask": 23.2, "fyToken": "102"},
                        {"symbol": "NSE:NIFTY2631024000PE", "option_type": "PE", "strike_price": 24000, "bid": 110.0, "ask": 110.5, "fyToken": "103"},
                        {"symbol": "NSE:NIFTY2631023800PE", "option_type": "PE", "strike_price": 23800, "bid": 21.0, "ask": 21.2, "fyToken": "104"},
                    ]
                else:
                    rows = [
                        {"symbol": "NSE:BANKNIFTY26MAR52000CE", "option_type": "CE", "strike_price": 52000, "bid": 400.0, "ask": 402.0, "fyToken": "201"},
                        {"symbol": "NSE:BANKNIFTY26MAR52000PE", "option_type": "PE", "strike_price": 52000, "bid": 420.0, "ask": 422.0, "fyToken": "202"},
                    ]
                return {"s": "ok", "data": {"optionsChain": rows}}

            def depth(self, data=None):
                sym = data["symbol"]
                px = 23.2 if "24200CE" in sym else 21.2 if "23800PE" in sym else 100.5
                return {"s": "ok", "d": {sym: {"bids": [{"price": px - 0.2, "volume": 130}], "ask": [{"price": px, "volume": 130}]}}}

        client = FyersLiveClient(sdk_client=RichChainSDK(), rate_limiter=RateLimiter(per_second=100))
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW.astimezone(timezone.utc)
            n_chain = client.executable_chain("NIFTY", 24000.0)
        syms = {c["symbol"] for c in n_chain["contracts"]}
        self.assertEqual(syms, {"NSE:NIFTY2631024000CE", "NSE:NIFTY2631024200CE", "NSE:NIFTY2631024000PE", "NSE:NIFTY2631023800PE"})

        # Verify _follow_research_depth tracks multiple unique pending strikes up to 2 exit marks.
        rt = TradingRuntime(var_root=self.root, fyers_client=client, use_db=False)
        for s_sym in ("NSE:NIFTY2631024500CE", "NSE:BANKNIFTY26MAR53000PE"):
            rt.contracts[s_sym] = dict(strike=24500, expiry="2026-03-10", fy_token="999", master_sha256="fix", lot_size=65)
        rt._research_pending = {
            "s1": dict(symbol="NSE:NIFTY2631024500CE", last_minute=NOW.replace(second=0).isoformat(), fy_token="999", master_sha256="fix"),
            "s2": dict(symbol="NSE:BANKNIFTY26MAR53000PE", last_minute=NOW.replace(second=0).isoformat(), fy_token="999", master_sha256="fix"),
        }
        later = NOW + timedelta(minutes=1)
        chains = {"NIFTY": {"contracts": []}, "BANKNIFTY": {"contracts": []}}
        with patch("trading.live_data.datetime", wraps=datetime) as clock:
            clock.now.return_value = later.astimezone(timezone.utc)
            rt._follow_research_depth(chains, later)
        self.assertEqual(len(chains["NIFTY"].get("exit_marks", [])), 1)
        self.assertEqual(len(chains["BANKNIFTY"].get("exit_marks", [])), 1)

    def test_backtester_underlying_fallback_and_exit_uncertain_reconcile(self):
        from trading.backtester import run_backtest
        from trading.indicators import Bar
        from trading.strategies import StrategySignal

        bars_n, bars_b = [], []
        for i in range(40):
            s = OPEN + timedelta(minutes=i)
            a = s + timedelta(minutes=1)
            bars_n.append(Bar(s, a, 24000, 24010, 23995, 24005, 0))
            bars_b.append(Bar(s, a, 52000, 52010, 51995, 52005, 0))

        class DualSignalStrategy:
            strategy_id = "dual_test"
            version = "1.0.0"
            description = "fixture"
            parameters = {}

            def evaluate(self, intel, underlying):
                ts = datetime.fromisoformat(intel["as_of_utc"])
                if ts == bars_n[35].available_at_utc:
                    return StrategySignal("dual_test", "1.0.0", underlying, SYMBOLS[underlying], "CE",
                                          0.9 if underlying == "BANKNIFTY" else 0.7, 0.003, 0.25, 2.5, "trending_up", "fix", {})
                return None

        t_entry = bars_n[35].available_at_utc
        t_exit = bars_n[36].available_at_utc
        opt_series = {
            # Higher-confidence BANKNIFTY exceeds INR 1,500 risk limit; NIFTY fits cleanly!
            "NSE:BANKNIFTY2631052000CE": {
                t_entry: {"strike": 52000, "bid": 400.0, "ask": 401.0, "bid_qty": 100, "ask_qty": 100, "lot_size": 30},
                t_exit: {"strike": 52000, "bid": 400.0, "ask": 401.0, "bid_qty": 100, "ask_qty": 100, "lot_size": 30},
            },
            # Wide-spread NIFTY contract must be ignored before affordable liquid contract.
            "NSE:NIFTY2631024000CE": {
                t_entry: {"strike": 24000, "bid": 20.0, "ask": 24.0, "bid_qty": 130, "ask_qty": 130, "lot_size": 65},
                t_exit: {"strike": 24000, "bid": 20.0, "ask": 24.0, "bid_qty": 130, "ask_qty": 130, "lot_size": 65},
            },
            "NSE:NIFTY2631024100CE": {
                t_entry: {"strike": 24100, "bid": 25.0, "ask": 25.2, "bid_qty": 130, "ask_qty": 130, "lot_size": 65},
                t_exit: {"strike": 24100, "bid": 45.0, "ask": 45.2, "bid_qty": 130, "ask_qty": 130, "lot_size": 65},
            },
        }
        bt = run_backtest(DualSignalStrategy(), bars_n, bars_b, option_series=opt_series)
        self.assertEqual(bt["trade_count"], 1)
        self.assertEqual(bt["trades"][0]["option_symbol"], "NSE:NIFTY2631024100CE")
        self.assertEqual(bt["trades"][0]["exit_reason"], "target")

        # EXIT_UNCERTAIN must fail reconciliation cleanly rather than reporting reconciled=True.
        broker = Mock()
        broker.get_orders.return_value = {"open": [], "executed": []}
        broker.get_positions.return_value = [{"instrumentToken": "123", "duration": "MIS", "qty": 65}]
        mgr = PaperExecutionManager(broker)
        mgr.active_position = Mock(status="EXIT_UNCERTAIN", option_symbol="NSE:NIFTY2631024100CE", units=65, instrument_token="123")
        with self.assertRaises(MegaBullExecutionError):
            mgr.reconcile(NOW)
        self.assertTrue(mgr.uncertain)

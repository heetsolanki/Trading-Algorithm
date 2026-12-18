"""Unit, integration, paper-execution, failure-injection, and dashboard tests for the autonomous platform."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from trading.backup import backup_full_system, verify_and_restore_backup
from trading.backtester import run_backtest
from trading.costs import build_costed_long_lot, leg_charges
from trading.dashboard import DashboardState, create_server
from trading.discovery import discover_candidates
from trading.doctor import run_diagnostics
from trading.execution import MegaBullClient, MegaBullExecutionError, PaperExecutionManager
from trading.history import IST, SYMBOLS
from trading.indicators import Bar, aggregate_bars, build_market_intelligence, detect_market_shock
from trading.live_data import FyersLiveClient, LiveDataError, RateLimiter
from trading.opportunity import score_opportunities
from trading.options_analytics import analyze_option_chain, bsm_greeks, bsm_price, implied_volatility
from trading.runtime import TradingRuntime
from trading.schedule import market_phase, session_schedule, trading_days_between
from trading.strategies import (
    CrossIndexDivergence,
    LogisticDirectionModel,
    LogisticEnsembleStrategy,
    MeanReversionExhaustion,
    MtfMomentumBreakout,
    VolatilityExpansionBreakout,
)
from trading.validation import qualify_strategy_stage_a, qualify_strategy_stage_b


def _synthetic_session_bars(day: date, *, start_nifty: float = 24000.0, start_bank: float = 52000.0,
                            drift_per_min: float = 0.00025, minutes: int = 120) -> tuple[list[Bar], list[Bar]]:
    """Create deterministic test Bars for software behavior tests (explicitly marked test-only)."""
    open_dt = datetime.combine(day, time(9, 15), IST).astimezone(timezone.utc)
    n_bars: list[Bar] = []
    b_bars: list[Bar] = []
    n_p = start_nifty
    b_p = start_bank
    for i in range(minutes):
        s_dt = open_dt + timedelta(minutes=i)
        a_dt = s_dt + timedelta(minutes=1)
        wave = 0.0007 if (i % 10 < 5) else -0.0006
        n_next = n_p * (1.0 + drift_per_min + wave)
        b_next = b_p * (1.0 + drift_per_min * 1.1 + wave * 1.1)
        n_bars.append(Bar(s_dt, a_dt, n_p, max(n_p, n_next) * 1.0002, min(n_p, n_next) * 0.9998, n_next, 0))
        b_bars.append(Bar(s_dt, a_dt, b_p, max(b_p, b_next) * 1.0002, min(b_p, b_next) * 0.9998, b_next, 0))
        n_p, b_p = n_next, b_next
    return n_bars, b_bars


class AutonomousPlatformTests(unittest.TestCase):
    def test_schedule_phases_and_holidays(self):
        hol = session_schedule(date(2026, 3, 3))
        self.assertFalse(hol.is_trading_day)
        self.assertEqual(hol.kind, "holiday")

        open_p = market_phase(datetime(2026, 3, 9, 10, 30, tzinfo=IST))
        self.assertTrue(open_p["entries_window_open"])
        self.assertFalse(open_p["square_off_required"])

        sq_p = market_phase(datetime(2026, 3, 9, 15, 20, tzinfo=IST))
        self.assertFalse(sq_p["entries_window_open"])
        self.assertTrue(sq_p["square_off_required"])
        self.assertEqual(trading_days_between(date(2026, 3, 2), date(2026, 3, 6)), 3)

    def test_indicators_aggregation_and_shock_detection(self):
        n_bars, b_bars = _synthetic_session_bars(date(2026, 3, 9), minutes=90)
        bars_5m = aggregate_bars(n_bars, 5)
        self.assertEqual(len(bars_5m), 18)
        # Drop one minute to verify gap never silently merges across missing minutes.
        gapped = n_bars[:12] + n_bars[13:]
        self.assertEqual(len(aggregate_bars(gapped, 5)), 17)

        as_of = n_bars[-1].available_at_utc
        intel = build_market_intelligence(n_bars, b_bars, as_of)
        self.assertFalse(intel["halt_entries"])
        self.assertIn(intel["indices"][SYMBOLS["NIFTY"]]["regime"]["primary_regime"], ("trending_up", "range_bound", "low_volatility", "high_volatility"))

        stale_shock = detect_market_shock(n_bars, as_of=as_of + timedelta(minutes=10), max_stale_seconds=120)
        self.assertTrue(stale_shock["halt_entries"])
        spread_shock = detect_market_shock(n_bars, as_of=as_of, quote={"bid": 100.0, "ask": 110.0}, max_spread_pct=0.03)
        self.assertTrue(spread_shock["halt_entries"])

    def test_options_analytics_bsm_iv_and_chain(self):
        spot, strike, t, r, q, vol = 24000.0, 24000.0, 7.0 / 365.0, 0.065, 0.0, 0.16
        ce = bsm_price(spot, strike, t, r, q, vol, "CE")
        pe = bsm_price(spot, strike, t, r, q, vol, "PE")
        # Put-call parity check: C - P = S*e^(-qT) - K*e^(-rT)
        import math
        rhs = spot * math.exp(-q * t) - strike * math.exp(-r * t)
        self.assertAlmostEqual(ce - pe, rhs, places=5)

        iv = implied_volatility(ce, spot, strike, t, r, q, "CE")
        self.assertIsNotNone(iv)
        self.assertAlmostEqual(iv, vol, places=4)
        self.assertIsNone(implied_volatility(1.0, 24000.0, 23000.0, t, r, q, "CE"))  # below intrinsic

        greeks = bsm_greeks(spot, strike, t, r, q, vol, "CE")
        self.assertGreater(greeks["delta"], 0.45)
        self.assertLess(greeks["theta_per_day"], 0.0)

        as_of = datetime(2026, 3, 9, 11, 0, tzinfo=IST)
        expiry = datetime(2026, 3, 12, 15, 30, tzinfo=IST)
        chain = analyze_option_chain([
            {"symbol": "NSE:NIFTY2631224000CE", "strike": 24000, "side": "CE", "bid": ce - 0.5, "ask": ce + 0.5, "ask_qty": 130, "oi": 100000, "prev_oi": 80000, "volume": 50000},
            {"symbol": "NSE:NIFTY2631224000PE", "strike": 24000, "side": "PE", "bid": pe - 0.5, "ask": pe + 0.5, "ask_qty": 130, "oi": 120000, "prev_oi": 90000, "volume": 45000},
        ], spot, expiry, as_of)
        self.assertEqual(chain["status"], "OK")
        self.assertEqual(chain["atm_strike"], 24000.0)
        self.assertEqual(chain["liquid_contract_count"], 2)
        self.assertAlmostEqual(chain["pcr_oi"], 1.2, places=3)

    def test_cost_model_and_backtester_invariants(self):
        buy_chg = leg_charges(Decimal("100.00"), 65, "BUY")
        sell_chg = leg_charges(Decimal("100.00"), 65, "SELL")
        self.assertEqual(buy_chg["stt"], Decimal("0.00"))
        self.assertGreater(buy_chg["stamp_duty"], Decimal("0.00"))
        self.assertGreater(sell_chg["stt"], Decimal("0.00"))
        self.assertEqual(sell_chg["stamp_duty"], Decimal("0.00"))

        lot, _ = build_costed_long_lot(
            option_type="CE", lot_size=65, entry_price=Decimal("25.00"),
            stop_price=Decimal("20.00"), target_price=Decimal("38.00"),
        )
        self.assertEqual(lot.side, "BUY CE")

        n_bars, b_bars = _synthetic_session_bars(date(2026, 3, 9), minutes=180)
        strat = MtfMomentumBreakout(min_score=0.20)
        # Without option_series and without proxy -> INSUFFICIENT DATA (never fabricates!).
        missing = run_backtest(strat, n_bars, b_bars, allow_bsm_proxy=False)
        self.assertEqual(missing["status"], "INSUFFICIENT DATA")

        # Disclosed proxy mode executes cleanly and enforces zero look-ahead.
        bt = run_backtest(strat, n_bars, b_bars, allow_bsm_proxy=True)
        self.assertEqual(bt["status"], "COMPLETED")
        self.assertEqual(bt["data_fidelity"], "DISCLOSED_BSM_ESTIMATE_NOT_OBSERVED")

        # No look-ahead check: prefix run produces identical entries up to cutoff.
        cutoff_idx = 100
        bt_prefix = run_backtest(strat, n_bars[:cutoff_idx], b_bars[:cutoff_idx], allow_bsm_proxy=True)
        full_early = [t["entry_time_utc"] for t in bt["trades"] if t["exit_time_utc"] <= n_bars[cutoff_idx - 1].available_at_utc.isoformat()]
        pref_early = [t["entry_time_utc"] for t in bt_prefix["trades"] if t["exit_reason"] != "mandatory_intraday_square_off"]
        for entry_ts in pref_early:
            self.assertIn(entry_ts, [t["entry_time_utc"] for t in bt["trades"]])

    def test_discovery_ml_and_honest_qualification_gates(self):
        n_all, b_all = [], []
        for d in (date(2026, 3, 5), date(2026, 3, 6), date(2026, 3, 9), date(2026, 3, 10)):
            nb, bb = _synthetic_session_bars(d, minutes=120)
            n_all.extend(nb)
            b_all.extend(bb)

        disc = discover_candidates(n_all, b_all, allow_bsm_proxy=True)
        self.assertGreaterEqual(disc["candidate_count"], 6)
        self.assertIn("pairs", disc["diversity"])

        # Qualification MUST NOT grant Stage A on BSM proxy alone.
        qual = qualify_strategy_stage_a(MtfMomentumBreakout(), n_all, b_all, allow_bsm_proxy=True, trials_tested=6)
        self.assertFalse(qual["stage_a_eligible"])
        self.assertEqual(qual["status"], "INSUFFICIENT DATA")
        self.assertFalse(qual["checks"]["observed_option_data"])

        # Stage B rejects if Stage A is False or insufficient paper trades.
        sb = qualify_strategy_stage_b([], stage_a_eligible=False)
        self.assertFalse(sb["stage_b_qualified"])
        sb2 = qualify_strategy_stage_b([{"net_pnl_inr": "100.00"}] * 5, stage_a_eligible=True)
        self.assertEqual(sb2["status"], "INSUFFICIENT DATA")

    def test_opportunity_scoring_and_megabull_execution_and_failure_injection(self):
        n_bars, b_bars = _synthetic_session_bars(date(2026, 3, 9), drift_per_min=0.00012, minutes=120)
        as_of = n_bars[-1].available_at_utc
        intel = build_market_intelligence(n_bars, b_bars, as_of)
        chains = {
            "NIFTY": {
                "contracts": [
                    {
                        "symbol": "NSE:NIFTY2631024300CE",
                        "instrument_token": "45001",
                        "strike": 24300,
                        "side": "CE",
                        "expiry": "2026-03-10",
                        "lot_size": 65,
                        "bid": 44.5,
                        "ask": 45.0,
                        "ask_qty": 195,
                    },
                    {
                        "symbol": "NSE:NIFTY2631024300PE",
                        "instrument_token": "45002",
                        "strike": 24300,
                        "side": "PE",
                        "expiry": "2026-03-10",
                        "lot_size": 65,
                        "bid": 40.0,
                        "ask": 40.6,
                        "ask_qty": 195,
                    },
                ]
            }
        }
        opp = score_opportunities(
            as_of=as_of,
            intel=intel,
            strategies=[MtfMomentumBreakout(min_score=0.15, stop_loss_pct=0.12, target_rr=2.8)],
            option_chains=chains,
        )
        self.assertEqual(opp["decision"], "TRADE CANDIDATE")
        self.assertIsNotNone(opp["selected_opportunity"])

        # Mock MegaBull server state + failure injection.
        orders_state = {"open": [], "executed": []}
        positions_state: list[dict] = []
        placed_calls = []

        def mock_transport(method, path, key, body):
            if method == "GET" and path == "/api/order/my":
                return 200, json.dumps(orders_state).encode()
            if method == "GET" and path == "/api/position/my":
                return 200, json.dumps(positions_state).encode()
            if method == "GET" and path == "/api/user/my":
                return 200, json.dumps({"id": 1}).encode()
            if method == "POST" and path == "/api/order/buysell":
                placed_calls.append(body)
                oid = 100 + len(placed_calls)
                if body["type"] == "BUY":
                    orders_state["executed"].append({
                        "id": oid, "instrumentToken": body["instrumentToken"],
                        "qty": body["qty"], "type": "BUY", "duration": "MIS", "status": "COMPLETE", "price": body["price"],
                    })
                    positions_state.append({
                        "instrumentToken": body["instrumentToken"], "duration": "MIS",
                        "qty": body["qty"], "type": "LONG",
                    })
                else:
                    orders_state["executed"].append({
                        "id": oid, "instrumentToken": body["instrumentToken"],
                        "qty": body["qty"], "type": "SELL", "duration": "MIS", "status": "COMPLETE", "price": body.get("price") or 30.0,
                    })
                    positions_state.clear()
                return 200, json.dumps({"id": oid, "status": "COMPLETE"}).encode()
            return 404, b"{}"

        mb = MegaBullClient("test-key", transport=mock_transport)
        mgr = PaperExecutionManager(mb)

        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(2)
        def submit(_):
            barrier.wait(timeout=5)
            return mgr.submit_entry(opp, intent_id="11111111-1111-1111-1111-111111111111", at=as_of)
        with ThreadPoolExecutor(2) as worker:
            results = list(worker.map(submit, range(2)))
        self.assertCountEqual([r["status"] for r in results], ["DUPLICATE_PREVENTED", "SUBMITTED"])
        r1 = next(r for r in results if r["status"] == "SUBMITTED")
        self.assertEqual(r1["status"], "SUBMITTED")
        # Duplicate prevention!
        r2 = mgr.submit_entry(opp, intent_id="11111111-1111-1111-1111-111111111111", at=as_of)
        self.assertEqual(r2["status"], "DUPLICATE_PREVENTED")
        self.assertEqual(len(placed_calls), 1)

        # Reconcile fill -> OPEN -> trigger target exit -> reconcile close.
        rec = mgr.reconcile(as_of + timedelta(seconds=5))
        self.assertTrue(rec["reconciled"])
        self.assertEqual(rec["active_status"], "OPEN")

        target_bid = float(opp["selected_opportunity"]["target_bid"])
        exit_act = mgr.manage_open_position(target_bid + 0.5, as_of + timedelta(minutes=2))
        self.assertEqual(exit_act["action"], "exit_submitted")
        self.assertEqual(exit_act["reason"], "target")
        mgr.reconcile(as_of + timedelta(minutes=2, seconds=5))
        self.assertEqual(len(mgr.completed_trades), 1)
        self.assertGreater(Decimal(mgr.completed_trades[0]["net_pnl_inr"]), Decimal("0"))

        # Prohibited short position injection -> raises & latches intervention.
        positions_state.append({"instrumentToken": "45001", "duration": "MIS", "qty": -65, "type": "SHORT"})
        with self.assertRaises(MegaBullExecutionError):
            mgr.reconcile(as_of + timedelta(minutes=3))
        self.assertTrue(mgr.intervention_required)

    def test_fyers_live_rate_limiter_and_snapshots(self):
        t = [0.0]
        limiter = RateLimiter(per_second=2, per_minute=5, per_day=10, clock=lambda: t[0])
        self.assertEqual(limiter.try_acquire(), (True, None))
        self.assertEqual(limiter.try_acquire(), (True, None))
        self.assertEqual(limiter.try_acquire()[0], False)
        t[0] += 1.1
        self.assertEqual(limiter.try_acquire(), (True, None))

        class FakeSDK:
            def get_profile(self):
                return {"s": "ok", "data": {"fy_id": "TEST123"}}
            def quotes(self, data=None):
                return {"s": "ok", "d": [{"n": "NSE:NIFTY50-INDEX", "v": {"lp": 24000.0, "bid": 0, "ask": 0}}]}
            def depth(self, data=None):
                return {"s": "ok", "d": {"NSE:NIFTY2631024000CE": {"ltp": 120.0, "bids": [{"price": 119.5, "volume": 130}], "ask": [{"price": 120.5, "volume": 195}]}}}
            def optionchain(self, data=None):
                return {"s": "ok", "data": {"expiryData": ["10-03-2026"], "optionsChain": [{"symbol": "NSE:NIFTY2631024000CE", "strike_price": 24000, "option_type": "CE", "ltp": 120.0, "bid": 119.5, "ask": 120.5, "bidQty": 130, "askQty": 195, "oi": 50000, "oich": 5000, "volume": 1000}]}}

        with tempfile.TemporaryDirectory() as tmp:
            client = FyersLiveClient(sdk_client=FakeSDK(), snapshot_dir=Path(tmp))
            self.assertTrue(client.verify_connection()["connected"])
            q = client.get_quotes(["NSE:NIFTY50-INDEX"])
            self.assertEqual(q["NSE:NIFTY50-INDEX"]["ltp"], 24000.0)
            d = client.get_depth("NSE:NIFTY2631024000CE")
            self.assertEqual(d["ask_qty"], 195)
            oc = client.get_option_chain("NIFTY")
            self.assertEqual(len(oc["contracts"]), 1)
            self.assertGreaterEqual(len(list(Path(tmp).glob("*.json"))), 4)

    def test_runtime_backup_dashboard_and_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            var_dir = root / "var"
            hist = var_dir / "history" / "dummy"
            hist.mkdir(parents=True)
            (hist / "manifest.json").write_text("{}", encoding="utf-8")

            # Backup + tamper check + restore.
            b_dest = root / "backup1"
            bk = backup_full_system(var_dir, b_dest)
            restored = root / "restored_var"
            res = verify_and_restore_backup(b_dest, bk["backup_sha256"], restored)
            self.assertTrue(res["verified"])
            self.assertTrue((restored / "history" / "dummy" / "manifest.json").is_file())

            # Runtime shadow tick + crash detection.
            rt = TradingRuntime(mode="shadow", var_root=var_dir, use_db=False)
            n_bars, b_bars = _synthetic_session_bars(date(2026, 3, 9), minutes=45)
            for nb, bb in zip(n_bars, b_bars):
                entry = rt.step_market_tick(at=nb.available_at_utc, nifty_bar=nb, banknifty_bar=bb)
                self.assertEqual(entry["mode"], "shadow")
            post = rt.run_post_market(at=datetime(2026, 3, 9, 15, 31, tzinfo=IST), create_backup=False)
            self.assertEqual(post["trades_completed"], 0)

            # Simulate uncertain prior state on disk.
            (var_dir / "runtime_state.json").write_text(json.dumps({"open_position": "NSE:TEST", "uncertain": True}), encoding="utf-8")
            rt2 = TradingRuntime(mode="paper", var_root=var_dir, use_db=False)
            self.assertTrue(rt2.detect_uncertain_restart())

            # Dashboard HTTP server endpoints.
            dash_state = DashboardState(rt, archive_root=var_dir / "history")
            server = create_server(dash_state, host="127.0.0.1", port=0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for path in ("/", "/api/overview", "/api/intelligence", "/api/strategies",
                             "/api/paper-trading", "/api/portfolio", "/api/research",
                             "/api/data-centre", "/api/audit"):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as resp:
                        self.assertEqual(resp.status, 200)
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/controls",
                    data=json.dumps({"action": "pause"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.loads(resp.read())["state"]["paused"])
            finally:
                server.shutdown()
                server.server_close()

        diag = run_diagnostics(check_db=False)
        self.assertTrue(diag["healthy"])

    def test_connectivity_classification_and_dashboard_verification(self):
        from trading.live_data import check_connectivity

        # 1. Expired FYERS token (code -15) vs MegaBull read-only auth failure vs success.
        class ExpiredFyersSDK:
            def quotes(self, data=None):
                return {"s": "error", "code": -15, "message": "secret_token_should_not_leak"}

        class WorkingFyersSDK:
            def quotes(self, data=None):
                return {"s": "ok", "d": [{"n": SYMBOLS["NIFTY"], "v": {"lp": 24150.5}}]}

        def mb_auth_fail(method, path, key, body):
            return 401, b'{"error":"unauthorized"}'

        def mb_ok(method, path, key, body):
            if path == "/api/order/my":
                return 200, b'{"open":[],"executed":[]}'
            if path == "/api/position/my":
                return 200, b'[]'
            return 404, b"{}"

        fyers_exp = FyersLiveClient(sdk_client=ExpiredFyersSDK())
        mb_fail_client = MegaBullClient("test-key", transport=mb_auth_fail)
        res_fail = check_connectivity(
            fyers_exp,
            mb_fail_client,
            now=datetime(2026, 3, 9, 17, 0, tzinfo=IST),  # market closed
        )
        self.assertFalse(res_fail["fyers"]["connected"])
        self.assertTrue(res_fail["fyers"]["token_expired"])
        self.assertEqual(res_fail["fyers"]["status"], "token_expired")
        self.assertNotIn("secret_token_should_not_leak", res_fail["fyers"]["error"])
        self.assertFalse(res_fail["megabull"]["connected"])
        self.assertEqual(res_fail["megabull"]["status"], "auth_failed")
        self.assertEqual(res_fail["market_status"]["phase"], "closed")

        # 2. Genuine verified responses mark both online independently of trading session or qualification.
        fyers_ok = FyersLiveClient(sdk_client=WorkingFyersSDK())
        mb_ok_client = MegaBullClient("test-key", transport=mb_ok)
        res_ok = check_connectivity(fyers_ok, mb_ok_client, now=datetime(2026, 3, 9, 17, 0, tzinfo=IST))
        self.assertTrue(res_ok["fyers"]["connected"])
        self.assertEqual(res_ok["fyers"]["verified_via"], "quotes")
        self.assertTrue(res_ok["megabull"]["connected"])
        self.assertEqual(res_ok["megabull"]["verified_via"], "readonly_orders_and_positions")
        self.assertTrue(res_ok["ready_for_paper"])

        # 3. Dashboard overview + refresh_connectivity control endpoint reflect verified state.
        with tempfile.TemporaryDirectory() as tmp:
            rt = TradingRuntime(
                mode="shadow",
                fyers_client=fyers_ok,
                execution_manager=PaperExecutionManager(mb_ok_client),
                var_root=Path(tmp),
                use_db=False,
            )
            dash_state = DashboardState(rt, archive_root=Path(tmp) / "history")
            rt.last_poll_minute = datetime.now(timezone.utc).replace(second=0, microsecond=0)
            dash_state.refresh_connectivity(reload_env=False)
            ov = dash_state.overview()
            self.assertTrue(ov["connectivity"]["fyers"]["connected"])
            self.assertTrue(ov["connectivity"]["megabull"]["connected"])
            self.assertFalse(ov["session_active"])

            # Verify refresh_connectivity control updates state when FYERS expires.
            rt.fyers = fyers_exp
            refreshed = dash_state.handle_control("refresh_connectivity", {})
            self.assertFalse(refreshed["connectivity"]["fyers"]["connected"])
            self.assertTrue(refreshed["connectivity"]["fyers"]["token_expired"])

    def test_stage_a_paper_gate_and_proxy_isolation(self):
        n_bars, b_bars = _synthetic_session_bars(date(2026, 3, 9), drift_per_min=0.00012, minutes=120)
        as_of = n_bars[-1].available_at_utc

        # 1. Paper runtime blocks entries without genuine Stage A eligibility.
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rt = TradingRuntime(mode="paper", var_root=root, use_db=False)
        for nb, bb in zip(n_bars, b_bars):
            last_entry = rt.step_market_tick(at=nb.available_at_utc, nifty_bar=nb, banknifty_bar=bb)
        self.assertEqual(last_entry["decision"], "NO TRADE")
        self.assertIn("no_verified_paper_strategies", last_entry["blockers"])

        # 2. Proxy qualification cannot authorize paper mode.
        proxy_report = {
            "strategy_id": "mtf_momentum_v1",
            "strategy_version": "1.0.0",
            "stage_a_eligible": True,
            "data_fidelity": "DISCLOSED_BSM_ESTIMATE_NOT_OBSERVED",
            "checks": {"observed_option_data": False},
        }
        with self.assertRaises(ValueError):
            rt.register_qualified_strategy(proxy_report)

        # 3. Proxy option chain cannot authorize opportunities.
        intel = build_market_intelligence(n_bars, b_bars, as_of)
        opp_proxy = score_opportunities(
            as_of=as_of,
            intel=intel,
            strategies=[MtfMomentumBreakout(min_score=0.15, stop_loss_pct=0.12, target_rr=2.8)],
            option_chains={"NIFTY": {"is_proxy": True, "contracts": [{"symbol": "NSE:NIFTY2631024300CE", "strike": 24300, "side": "CE", "lot_size": 65, "bid": 44.5, "ask": 45.0, "ask_qty": 195}]}},
        )
        self.assertEqual(opp_proxy["decision"], "NO TRADE")

        # 4. Backtester with observed option_series never silently substitutes BSM on missing bar.
        opt_series = {"NSE:NIFTY2631024300CE": {n_bars[-2].available_at_utc: {"bid": 44.5, "ask": 45.0, "close": 44.8}}}
        bt = run_backtest(MtfMomentumBreakout(min_score=0.15), n_bars, b_bars, option_series=opt_series)
        self.assertEqual(bt["status"], "COMPLETED")
        self.assertEqual(bt["data_fidelity"], "observed_option_series")

        # 5. LTP alone must fail closed without manufacturing a completed candle.
        class FakeLiveSDK:
            def get_profile(self):
                return {"s": "ok", "data": {"fy_id": "LIVE1"}}
            def quotes(self, data=None):
                return {"s": "ok", "d": [
                    {"n": SYMBOLS["NIFTY"], "v": {"lp": 24300.0, "volume": 0}},
                    {"n": SYMBOLS["BANKNIFTY"], "v": {"lp": 52500.0, "volume": 0}},
                ]}
            def optionchain(self, data=None):
                return {"s": "ok", "data": {"expiryData": ["10-03-2026"], "optionsChain": []}}

        with tempfile.TemporaryDirectory() as tmp:
            rt_live = TradingRuntime(
                mode="shadow",
                fyers_client=FyersLiveClient(sdk_client=FakeLiveSDK(), snapshot_dir=Path(tmp)),
                var_root=Path(tmp),
                use_db=False,
            )
            tick = rt_live.poll_live_tick(at=as_of)
            self.assertEqual(tick["mode"], "shadow")
            self.assertEqual(rt_live.state.consecutive_data_failures, 1)
            self.assertFalse(rt_live.nifty_bars)
            self.assertIn("live_evidence_missing_or_stale", tick["blockers"])

    @unittest.skipUnless(
        __import__("os").environ.get("TRADING_TEST_POSTGRES") == "1",
        "requires local PostgreSQL test database",
    )
    def test_migration_008_autonomous_schema(self):
        import os
        import uuid
        import psycopg
        from trading import catalog

        db_name = "trading_test_auto_" + uuid.uuid4().hex[:12]
        admin_db = os.environ.get("PGDATABASE", "trading_catalog_test")
        with psycopg.connect(dbname=admin_db, host="127.0.0.1", autocommit=True) as admin:
            admin.execute(f"CREATE DATABASE {db_name}")
        old_db = os.environ.get("PGDATABASE")
        os.environ["PGDATABASE"] = db_name
        try:
            with catalog.database() as conn:
                catalog._schema(conn, install=True, autonomous=True)
                ver, = conn.execute("SELECT max(version) FROM trading_audit.migration").fetchone()
                self.assertEqual(ver, 9)
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT tablename FROM pg_tables WHERE schemaname='trading_audit'"
                    ).fetchall()
                }
                self.assertTrue(
                    {"strategy_registry", "decision_audit", "paper_order_journal", "paper_trade_ledger", "runtime_control", "daily_report"}
                    <= tables
                )
            with tempfile.TemporaryDirectory() as tmp:
                rt = TradingRuntime(var_root=Path(tmp), use_db=True)
                strategy = rt.strategies[0]
                sid = strategy.strategy_id
                result = rt.qualify([strategy])
                self.assertFalse(result[sid]["stage_a_eligible"])
                other = TradingRuntime(var_root=Path(tmp), use_db=True)
                other.load_qualifications()
                self.assertEqual(other.qualification_reports, result)
                self.assertFalse(other.qualified_strategy_ids)
                with catalog.database() as conn:
                    conn.execute("UPDATE trading_audit.strategy_registry SET lifecycle_state='suspended'")
                other.load_qualifications()
                self.assertFalse(other.qualification_reports)
                self.assertFalse(other.qualified_strategy_ids)
                with self.assertRaises(ValueError):
                    other.qualify([strategy])
                report = rt.advance_session(datetime(2026, 3, 9, 15, 30, tzinfo=IST))
                self.assertTrue(report["backup"]["postgres_included"])
                with catalog.database() as conn:
                    saved = conn.execute("SELECT report_sha256 FROM trading_audit.daily_report").fetchone()
                    self.assertEqual(saved[0], report["report_sha256"])

                # Verify isolated full PostgreSQL + archive restoration (including committed daily_report) into a fresh DB.
                full_bk = backup_full_system(Path(tmp), Path(tmp) / "post_eod_backup", db_conn_factory=catalog.database)
                restore_db = "trading_test_restore_" + uuid.uuid4().hex[:12]
                with psycopg.connect(dbname=admin_db, host="127.0.0.1", autocommit=True) as admin:
                    admin.execute(f"CREATE DATABASE {restore_db}")
                try:
                    os.environ["PGDATABASE"] = restore_db
                    restored_dir = Path(tmp) / "restored_full"
                    restore_res = verify_and_restore_backup(
                        Path(full_bk["backup_path"]),
                        full_bk["backup_sha256"],
                        restored_dir,
                        db_conn_factory=catalog.database,
                    )
                    self.assertTrue(restore_res["verified"])
                    self.assertTrue(restore_res["postgres_restored"])
                    self.assertIn("daily_report", restore_res["restored_tables"])
                    self.assertIn("strategy_registry", restore_res["restored_tables"])
                    with catalog.database() as conn:
                        restored_rep = conn.execute("SELECT report_sha256 FROM trading_audit.daily_report").fetchone()
                        self.assertEqual(restored_rep[0], report["report_sha256"])
                finally:
                    os.environ["PGDATABASE"] = db_name
                    with psycopg.connect(dbname=admin_db, host="127.0.0.1", autocommit=True) as admin:
                        admin.execute(f"DROP DATABASE IF EXISTS {restore_db} WITH (FORCE)")
        finally:
            if old_db is None:
                os.environ.pop("PGDATABASE", None)
            else:
                os.environ["PGDATABASE"] = old_db
            with psycopg.connect(dbname=admin_db, host="127.0.0.1", autocommit=True) as admin:
                admin.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")

    def test_backup_windows_rename_retry_and_stale_warning_clearing(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            var_dir = Path(tmp) / "var"
            (var_dir / "history" / "dummy").mkdir(parents=True)
            (var_dir / "history" / "dummy" / "manifest.json").write_text("{}", encoding="utf-8")

            # Transient WinError 5 / 32 during directory rename succeeds on retry.
            orig_rename = Path.rename
            calls = []

            def flaky_rename(self_path, dst):
                calls.append(self_path)
                if len(calls) <= 2:
                    err = PermissionError("Access is denied")
                    err.winerror = 5 if len(calls) == 1 else 32
                    raise err
                return orig_rename(self_path, dst)

            with patch.object(Path, "rename", flaky_rename), patch("trading.archive.time.sleep") as sleeper:
                bk = backup_full_system(var_dir, Path(tmp) / "bk1")
            self.assertEqual(len(calls), 3)
            self.assertEqual(sleeper.call_count, 2)
            self.assertTrue(bk["backup_sha256"])

            # Stale backup failure warning clears after a succeeding backup, and final reports are preserved.
            rt = TradingRuntime(mode="shadow", var_root=var_dir, use_db=False)
            rt.state.errors.append("Daily backup failed. Check disk and local PostgreSQL.")
            n_bars, b_bars = _synthetic_session_bars(date(2026, 3, 9), minutes=35)
            rt.step_market_tick(at=n_bars[-1].available_at_utc, nifty_bar=n_bars[-1], banknifty_bar=b_bars[-1])
            first_rep = rt.run_post_market(at=datetime(2026, 3, 9, 15, 31, tzinfo=IST), create_backup=True)
            self.assertTrue(first_rep["backup"]["backup_sha256"])
            self.assertFalse(any("Daily backup failed" in e for e in rt.state.errors))
            self.assertEqual(first_rep["decisions_evaluated"], 1)

            # Simulated fresh post-close restart must not overwrite existing FINAL_RECONCILED file on disk.
            rt2 = TradingRuntime(mode="shadow", var_root=var_dir, use_db=False)
            second_rep = rt2.run_post_market(at=datetime(2026, 3, 9, 20, 0, tzinfo=IST), create_backup=False)
            self.assertEqual(second_rep["report_sha256"], first_rep["report_sha256"])
            self.assertEqual(second_rep["decisions_evaluated"], 1)


if __name__ == "__main__":
    unittest.main()

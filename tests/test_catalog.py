import contextlib
import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from psycopg import sql

from trading import catalog
from trading import recovery
from trading.__main__ import main
from trading.archive import save_capture, json_digest
from trading.history import HistoryRequest, IST, SYMBOLS
from trading.holdout import declare_holdout, evaluate_holdout_once, holdout_status
from trading.policy import LongLot
from trading.portfolio import PortfolioLedger, PortfolioSnapshot, portfolio_status


class CatalogConfigTests(unittest.TestCase):
    def test_registration_requires_capture_digest(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            catalog.register_index_capture(Path("."), "../history")

    def test_requires_explicit_local_database_name(self):
        for invalid in ("", "host=example.invalid", "postgresql://example.invalid/db"):
            with self.subTest(invalid=invalid), patch.dict(os.environ, PGDATABASE=invalid):
                with self.assertRaisesRegex(ValueError, "Set PGDATABASE"), catalog.database():
                    self.fail("Invalid configuration opened a connection")


@unittest.skipUnless(os.environ.get("TRADING_TEST_POSTGRES") == "1", "requires local PostgreSQL test database")
class PostgresCatalogTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get("PGDATABASE") != "trading_catalog_test":
            self.fail("Set PGDATABASE=trading_catalog_test to run PostgreSQL integration tests")
        # Every case owns a freshly created database. Never clear an existing catalog.
        self.admin = psycopg.connect(dbname="trading_catalog_test", host="127.0.0.1",
                                     hostaddr="127.0.0.1", autocommit=True, connect_timeout=5)
        self.addCleanup(self.admin.close)
        self.enterContext(patch.dict(os.environ, PGDATABASE=self.fresh_database()))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.temp / "history"
        self.day = date(2026, 3, 9)
        self.cutoff = datetime(2026, 3, 9, 9, 20, tzinfo=IST)
        start = int(self.cutoff.replace(minute=15).timestamp())
        rows = [[start + 60*i, 10, 12, 9, 11, 0] for i in range(375)]
        self.raw = json.dumps(dict(s="ok", candles=rows)).encode()
        for name in SYMBOLS:
            self.capture(name)


    def holdout_fixture(self, name="test_candidate", session="2026-03-09"):
        # Only identifiers and metadata in a disposable database; no market observations.
        spec = dict(experiment=name, sessions={session: "1"*64}, research_rows_sha256="2"*64)
        folds = [dict(evaluation=session)]
        report = dict(experiment=name, specification=spec, specification_sha256=json_digest(spec),
                      research_rows_sha256=spec["research_rows_sha256"], evidence="DEVELOPMENT ONLY",
                      decision="NO TRADE", entries_enabled=False)
        for field in ("folds", "reference_folds", "non_overlapping_reference_folds"):
            report[field], report[field + "_sha256"] = folds, json_digest(folds)
        candidate = catalog.record_strategy_experiment(report)["experiment_sha256"]
        plan = dict(format_version=1, first_session="2026-03-16", last_session="2026-03-20",
                    dataset_sha256=catalog.digest(b"sealed software fixture"), experiments=[candidate],
                    protocol=dict(metric="fixture metric", reference="fixture reference", acceptance_rule="fixture rule"))
        return plan, report

    def test_observed_pipeline_in_isolated_catalog_and_reconciled_forward_ledger(self):
        from test_resilience import simulated
        from test_session_integration import Feed
        from trading.dashboard import DashboardState
        from trading.execution import PaperExecutionManager
        from trading.live_data import FyersLiveClient
        from trading.runtime import TradingRuntime
        from trading.strategies import VolatilityExpansionBreakout

        # Real minute grid, evaluator and PostgreSQL. Only provider data and the session
        # master are fixtures. No credentials or network transports are used here.
        n, b, series = simulated(11, minutes=360)
        master = {}
        for name in SYMBOLS:
            for side in ("CE", "PE"):
                master[f"NSE:{name}TEST{side}"] = dict(strike=24050, lot_size=65, expiry="2026-03-31",
                                                       master_sha256="a"*64, fy_token=str(len(master)+1))
        client = FyersLiveClient(sdk_client=Mock(), snapshot_dir=self.temp / "live")
        for nb, bb in zip(n, b):
            at = nb.available_at_utc
            stamp = at.isoformat()
            chains = {}
            for name in SYMBOLS:
                contracts = [dict(series["NSE:NIFTYTESTCE"][at], **{"symbol": symbol, "side": symbol[-2:]}) | spec
                             for symbol, spec in master.items() if symbol.startswith("NSE:" + name)]
                chains[name] = dict(underlying=name, observed_at_utc=stamp, contracts=contracts)
            candles = {name: [int(bar.start_utc.timestamp()), bar.open, bar.high, bar.low, bar.close, 0]
                       for name, bar in zip(("NIFTY", "BANKNIFTY"), (nb, bb))}
            raw = json.dumps(dict(received_utc=stamp, endpoint="paired", payload=dict(
                source="FYERS_HISTORY_AND_BOOK", as_of=stamp, chains=chains, candles=candles))).encode()
            client.snapshot_dir.mkdir(exist_ok=True)
            (client.snapshot_dir / f"paired_{catalog.digest(raw)[:16]}.json").write_bytes(raw)
        strategy = VolatilityExpansionBreakout()
        sid = strategy.strategy_id
        self.enterContext(patch("trading.session_evidence.session_contracts", return_value=master))
        broker = Mock()
        broker.get_orders.return_value = dict(open=[], executed=[])
        broker.get_positions.return_value = []
        mgr = PaperExecutionManager(broker)
        rt = TradingRuntime(var_root=self.temp, use_db=True, strategies=[strategy], execution_manager=mgr)
        dash = DashboardState(rt)
        self.assertEqual(rt.state.mode, "shadow")
        dash.handle_control("set_mode", {"mode": "paper"})
        # Use an entirely later session for the live simulation, outside the 11 assessment days.
        future_n, future_b, future_series = simulated(12, minutes=360)
        at = future_n[-360 + 34].available_at_utc
        self.assertGreater(at, n[-1].available_at_utc)
        before = rt.step_market_tick(at=at - timedelta(minutes=1))
        self.assertIn("no_verified_paper_strategies", before["blockers"])
        broker.place_order.assert_not_called()
        rt.load_qualifications()
        self.assertIn(sid, rt.experimental_reports)
        rt._registry_retry = True
        report = rt.qualify(rt.strategies, changed_only=True)[sid]
        self.assertEqual(report["evidence"]["observations"], 3960)
        self.assertEqual(report["walk_forward"]["oos_trade_count"], 21)
        self.assertEqual(report["status"], "STAGE_A_ELIGIBLE", report["failed_checks"])
        self.assertTrue(all(report["checks"].values()))
        self.assertEqual(rt.qualified_strategy_ids, {sid})
        self.assertEqual(rt.forward_reports[sid]["observed_paper_trades"], 0)
        self.assertTrue(dash.strategies()["strategies"][0]["paper_authorized"])
        # Verify persisted identity on a separate reader. Keep the original runtime for entry.
        reboot = TradingRuntime(var_root=self.temp, use_db=True, strategies=[strategy])
        reboot.load_qualifications()
        self.assertEqual(reboot.qualified_strategy_ids, {sid}, reboot.state.errors)
        self.assertEqual(reboot.qualification_reports[sid], report)
        self.addCleanup(rt._paper_worker.shutdown)
        rt.fyers = FyersLiveClient(sdk_client=Feed())
        rt.contracts = master
        broker.instrument_tokens.return_value = {symbol: str(10000 + i) for i, symbol in enumerate(master)}
        self.assertTrue(rt.run_pre_market(at)["ready"])
        broker.get_positions.side_effect = TimeoutError("fixture")
        with patch("trading.live_data.time.sleep"):
            dash.refresh_connectivity(reload_env=False)
        self.assertFalse(rt.state.pre_market_passed)
        broker.get_positions.side_effect = None
        dash.refresh_connectivity(reload_env=False)
        self.assertFalse(rt.state.pre_market_passed)
        self.assertTrue(rt.run_pre_market(at)["ready"])
        broker.instrument_tokens.assert_called_once()
        rt.nifty_bars, rt.banknifty_bars = future_n[-360:-325], future_b[-360:-325]
        for chain in chains.values():
            chain["observed_at_utc"] = at.isoformat()
            for contract in chain["contracts"]:
                contract.update(future_series["NSE:NIFTYTESTCE"][at],
                                instrument_token=rt.instrument_tokens[contract["symbol"]])
        broker.place_order.side_effect = [{"id": 101}, {"id": 102}]
        tick = rt.step_market_tick(at=at, option_chains=chains)
        self.assertEqual(tick["decision"], "TRADE CANDIDATE", tick["blockers"])
        pos = mgr.active_position
        order = dict(id=101, type="BUY", status="COMPLETE", duration="MIS", qty=pos.units,
                     price=float(pos.entry_price), instrumentToken=pos.instrument_token)
        broker.get_orders.return_value["executed"] = [order]
        broker.get_positions.return_value = [dict(instrumentToken=pos.instrument_token, duration="MIS", qty=pos.units)]
        mgr.manage_open_position(46, at + timedelta(minutes=1))
        self.assertEqual(broker.place_order.call_count, 2)
        broker.get_orders.return_value["executed"].append(order | dict(id=102, type="SELL", price=46))
        broker.get_positions.return_value = []
        rt.monitor_position(at + timedelta(minutes=2))
        self.assertEqual(rt.forward_reports[sid]["observed_paper_trades"], 1)
        self.assertIsNone(mgr.active_position)
        rt._ledger_count = 0
        rt._sync_closes()
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.paper_trade_ledger").fetchone(), (1,))
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.paper_order_journal").fetchone(), (2,))

    def test_experimental_fill_restart_and_qualified_cohort_isolation(self):
        from trading.execution import PaperExecutionManager
        from trading.paper_ledger import evaluate_forward
        from trading.runtime import TradingRuntime
        from trading.strategies import VolatilityExpansionBreakout
        from test_resilience import simulated

        strategy = VolatilityExpansionBreakout()
        broker = Mock()
        broker.get_orders.return_value = dict(open=[], executed=[])
        broker.get_positions.return_value = []
        broker.place_order.side_effect = [{"id": 301}, {"id": 302}]
        mgr = PaperExecutionManager(broker)
        rt = TradingRuntime(mode="paper", var_root=self.temp, use_db=True, strategies=[strategy], execution_manager=mgr)
        rt.load_qualifications()
        self.assertNotIn(strategy.strategy_id, rt.qualification_reports)
        self.assertEqual(rt.paper_strategy_ids, {strategy.strategy_id})
        self.assertFalse(rt.qualified_strategy_ids)
        n, b, quotes = simulated()
        at = n[34].available_at_utc
        rt.nifty_bars, rt.banknifty_bars = n[:35], b[:35]
        rt.state.active_session = at.date().isoformat()
        rt.state.pre_market_passed, rt._prepared_mode = True, "paper"
        chains = {}
        for name in SYMBOLS:
            rows = []
            for side in ("CE", "PE"):
                symbol = f"NSE:{name}TEST{side}"
                token = str(501 + len(rt.contracts))
                spec = dict(strike=24050, expiry="2026-03-31", lot_size=65, fy_token=token, master_sha256="a"*64)
                rt.contracts[symbol], rt.instrument_tokens[symbol] = spec, token
                rows.append(quotes["NSE:NIFTYTESTCE"][at] | spec | dict(side=side, symbol=symbol, instrument_token=token))
            chains[name] = dict(underlying=name, observed_at_utc=at.isoformat(), contracts=rows)
        rt.state.paused = True
        self.assertIn("runtime_paused", rt.step_market_tick(at=at, option_chains=chains)["blockers"])
        broker.place_order.assert_not_called()
        rt.state.paused = False
        entry = rt.step_market_tick(at=at, option_chains=chains)
        self.assertEqual(entry["execution"]["execution_class"], "experimental_paper", entry)
        pos = mgr.active_position
        self.assertIsNone(pos.stage_a_sha256)
        broker.get_orders.return_value["open"] = [dict(id=301, type="BUY", status="PENDING", duration="MIS",
                                                       qty=pos.units, instrumentToken=pos.instrument_token)]
        self.assertIn("duplicate_entry_minute", rt.step_market_tick(at=at, option_chains=chains)["blockers"])
        broker.place_order.assert_called_once()
        recovered = PaperExecutionManager(broker)
        reboot = TradingRuntime(mode="paper", var_root=self.temp, execution_manager=recovered, strategies=[strategy], use_db=True)
        self.assertTrue(reboot.detect_uncertain_restart())
        self.assertEqual(pos.authorization, recovered.active_position.authorization)
        self.assertEqual(mgr.submitted_intents, recovered.submitted_intents)
        # Registry changes after entry cannot promote the close.
        with catalog.database() as conn:
            conn.execute("UPDATE trading_audit.strategy_registry SET lifecycle_state='suspended'")
        reboot.load_qualifications()
        self.assertFalse(reboot.paper_strategy_ids)
        buy = dict(id=301, type="BUY", status="COMPLETE", duration="MIS", qty=pos.units,
                   price=float(pos.entry_price), instrumentToken=pos.instrument_token)
        broker.get_orders.return_value["open"] = []
        broker.get_orders.return_value["executed"] = [buy]
        broker.get_positions.return_value = [dict(instrumentToken=pos.instrument_token, duration="MIS", qty=pos.units)]
        recovered.manage_open_position(46, at + timedelta(minutes=1))
        broker.get_orders.return_value["executed"].append(buy | dict(id=302, type="SELL", price=46))
        broker.get_positions.return_value = []
        reboot.monitor_position(at + timedelta(minutes=2))
        reboot._sync_closes()
        self.assertEqual(recovered.completed_trades[0]["execution_class"], "experimental_paper")
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.paper_order_journal").fetchone(), (2,))
            forward = evaluate_forward(conn, strategy.strategy_id, strategy.version, "b"*64)
            self.assertEqual(forward["observed_paper_trades"], 0)

        from trading.paper_ledger import record_close, reserve_entry
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.paper_entry_intent").fetchone(), (1,))
            with self.assertRaisesRegex(ValueError, "already reserved"):
                reserve_entry(conn, pos.intent_id, pos.authorization)
            relabeled = recovered.completed_trades[0] | dict(execution_class="qualified_paper", stage_a_sha256="b"*64)
            with self.assertRaisesRegex(ValueError, "disagrees with entry"):
                record_close(conn, relabeled)

            conn.execute("UPDATE trading_audit.paper_order_journal SET price=price+1 WHERE side='SELL'")
            with self.assertRaisesRegex(ValueError, "fill verification"):
                record_close(conn, recovered.completed_trades[0])

    def test_paper_provenance_upgrade_preserves_version_eight_rows(self):
        with catalog.database() as conn:
            catalog._schema(conn, install=True, attempts=True)
            script = catalog.AUTONOMOUS_MIGRATION.read_text(encoding="utf-8")
            conn.execute(script)
            conn.execute("INSERT INTO trading_audit.migration VALUES (8,%s)", (catalog.digest(script.encode()),))
            intent = uuid4()
            payload = {"stage_a_sha256": "a"*64}
            conn.execute("""INSERT INTO trading_audit.paper_trade_ledger
                         (intent_id,strategy_id,strategy_version,option_symbol,net_pnl_inr,gross_pnl_inr,costs_inr,
                          exit_reason,closed_at_utc,payload)
                         VALUES (%s,'legacy','1','fixture',10,15,5,'target',%s,%s)""",
                         (intent, self.cutoff, json.dumps(payload)))
            for _ in range(2):
                catalog._schema(conn, install=True, autonomous=True)
                self.assertEqual(conn.execute("SELECT intent_id,payload FROM trading_audit.paper_trade_ledger").fetchall(),
                                 [(intent, payload)])
                self.assertEqual(conn.execute("SELECT max(version) FROM trading_audit.migration").fetchone(), (9,))

    def test_restricted_and_corrupted_registrations_are_not_reenrolled(self):
        from trading.runtime import TradingRuntime
        rt = TradingRuntime(var_root=self.temp, use_db=True)
        rt.load_qualifications()
        self.assertEqual(len(rt.paper_strategy_ids), 8)
        with catalog.database() as conn:
            for strategy, state in zip(rt.strategies, ("restricted", "retired", "suspended")):
                conn.execute("UPDATE trading_audit.strategy_registry SET lifecycle_state=%s WHERE strategy_id=%s",
                             (state, strategy.strategy_id))
            conn.execute("""UPDATE trading_audit.strategy_registry SET qualification_report =
                          qualification_report - 'policy_sha256' WHERE strategy_id=%s""", (rt.strategies[3].strategy_id,))
        rt.load_qualifications()
        self.assertEqual(rt.paper_strategy_ids, {s.strategy_id for s in rt.strategies[4:]})
        rt.qualify(rt.strategies, changed_only=True)
        self.assertEqual(rt.paper_strategy_ids, {s.strategy_id for s in rt.strategies[4:]})
        self.assertEqual(rt.assessment_status[rt.strategies[3].strategy_id], "verification_failed")
        (self.temp / "live").mkdir(exist_ok=True)
        (self.temp / "live" / "paired_damaged.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Rejected paired evidence"):
            rt.qualify(rt.strategies, changed_only=True)
        self.assertFalse(rt.paper_strategy_ids)
        self.assertTrue(rt._registry_retry)

    def test_candidate_reassessment_archives_previous_policy_and_does_not_grant_entry(self):
        from trading.runtime import TradingRuntime
        from trading.costs import policy_fingerprint
        from trading.progress import registry_snapshot
        rt = TradingRuntime(var_root=self.temp, use_db=True)
        s = rt.strategies[0]
        q = rt.qualify([s])[s.strategy_id]
        old = {k: v for k, v in q.items() if k not in ("qualification_sha256", "policy_sha256")}
        old["qualification_sha256"] = json_digest(old)
        rt._persist_strategy_qualification(old)
        rt.load_qualifications()
        self.assertEqual(rt.assessment_status[s.strategy_id], "reassessment_required")
        self.assertFalse(rt.qualified_strategy_ids)
        refreshed = rt.qualify([s], changed_only=True)[s.strategy_id]
        self.assertEqual(refreshed["policy_sha256"], policy_fingerprint())
        file = self.temp / "qualification_history" / (old["qualification_sha256"] + ".json")
        self.assertEqual(json.loads(file.read_bytes())["report"], old)
        self.assertEqual(registry_snapshot([s])[s.strategy_id]["report"], refreshed)
        self.assertFalse(rt.qualified_strategy_ids)

    def test_closing_assessment_supplement_is_bound_to_immutable_eod(self):
        from trading.runtime import TradingRuntime
        rt = TradingRuntime(var_root=self.temp, use_db=True)
        strategy = rt.strategies[0]
        rt.qualify([strategy])
        day = self.day.isoformat()
        report = rt.run_post_market(self.cutoff.replace(hour=15, minute=31), create_backup=False)
        self.assertEqual(report["assessment_delivery"], "pending")
        path = self.temp / f"daily_report_{day}.json"
        original = path.read_bytes()
        rt.finalize_closing_assessment(day)
        supplement = rt.closing_assessments[day]
        self.assertEqual(supplement["assessments"][strategy.strategy_id]["status"], "completed")
        self.assertEqual(supplement["report_sha256"], report["report_sha256"])
        rt.finalize_closing_assessment(day)
        self.assertEqual(path.read_bytes(), original)
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.closing_assessment").fetchone(), (1,))

    def test_external_flat_recovery_transaction_and_restart(self):
        from trading.execution import PaperExecutionManager, TrackedPosition
        from trading.runtime import TradingRuntime
        from trading.paper_ledger import reserve_entry
        from trading.history import IST
        from datetime import timezone
        now = datetime.now(timezone.utc)
        day = now.astimezone(IST).date().isoformat()
        intent = str(uuid4())
        auth = dict(registry_sha256="a"*64, policy_sha256="b"*64, decision_sha256="c"*64,
                    execution_class="experimental_paper", stage_a_sha256=None,
                    contract=dict(symbol="fixtureCE", instrument_token="123"))
        broker = Mock()
        mgr = PaperExecutionManager(broker)
        rt = TradingRuntime(mode="paper", var_root=self.temp, use_db=True, execution_manager=mgr)
        rt.load_qualifications()
        with catalog.database() as conn:
            reserve_entry(conn, intent, auth)
        pos = TrackedPosition(intent_id=intent, entry_order_id=101, instrument_token="123",
            option_symbol="fixtureCE", strategy_id="fixture", strategy_version="1", underlying="NIFTY",
            side="CE", units=65, entry_price=Decimal(78), stop_price=Decimal(58), target_price=Decimal(122),
            planned_loss_inr=Decimal(1400), entry_costs_inr=Decimal(30), opened_at_utc=now.isoformat(),
            regime="unknown", authorization=auth)
        mgr.active_position = pos
        mgr.submitted_intents[intent] = dict(status="SUBMITTED", order_id=101)
        mgr.session_day = day
        mgr.daily_stop = True
        rt.entry_intent = dict(intent_id=intent, authorization=auth)
        rt.state.emergency_stop = rt.state.crash_uncertain = True
        rt.save_state()
        backup = rt.state_file.read_bytes()
        buy = dict(id=101, type="BUY", qty=65, duration="MIS", status="COMPLETE", instrumentToken="123",
                   price=77.8, modifiedTimestamp=now.isoformat())
        broker.get_orders.return_value = dict(open=[], executed=[buy, buy | dict(id=102, price=74.45),
                                                                buy | dict(id=103,type="SELL",qty=130,price=73.65)])
        broker.get_positions.return_value = [dict(instrumentToken="123", duration="MIS", qty=0, pl=-322.4)]
        with patch("trading.catalog.database", side_effect=OSError("offline")), self.assertRaises(OSError):
            rt.clear_crash_and_intervention()
        self.assertIs(mgr.active_position, pos)
        self.assertTrue(rt.state.emergency_stop)
        rt.clear_crash_and_intervention()
        self.assertTrue(rt.state.paused)
        self.assertFalse(rt.state.emergency_stop)
        self.assertIsNone(mgr.active_position)
        self.assertEqual(mgr.completed_today, 2)
        self.assertTrue(mgr.daily_stop)
        self.assertLess(mgr.risk_limits()["daily"], 3000)
        self.assertEqual(mgr.completed_trades, [])
        reboot = TradingRuntime(mode="shadow", var_root=self.temp, use_db=True, execution_manager=PaperExecutionManager(broker))
        self.assertFalse(reboot.detect_uncertain_restart())
        self.assertEqual(reboot.exec_mgr.external_reviews, mgr.external_reviews)
        reboot.clear_crash_and_intervention()
        self.assertEqual(next((self.temp/"incident_evidence"/"checkpoints").iterdir()).read_bytes(), backup)
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.decision_audit WHERE decision='EXTERNAL_ACCOUNT_REVIEW'").fetchone(), (1,))
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.paper_trade_ledger").fetchone(), (0,))
        broker.place_order.assert_not_called()

    def test_completed_assessment_needs_no_supplement(self):
        from trading.runtime import TradingRuntime
        rt = TradingRuntime(var_root=self.temp, use_db=True)
        rt.qualify(rt.strategies)
        report = rt.run_post_market(self.cutoff.replace(hour=15, minute=31), create_backup=False)
        self.assertEqual(report["assessment_delivery"], "completed")
        rt.finalize_closing_assessment(self.day.isoformat())
        self.assertFalse(rt.closing_assessments)

    def test_decision_outage_survives_restart_and_replays_once(self):
        from trading.runtime import TradingRuntime
        rt = TradingRuntime(var_root=self.temp, use_db=True)
        with patch("trading.catalog.database", side_effect=OSError("private")):
            rt.step_market_tick(at=self.cutoff)
        self.assertEqual(len(rt._audit_pending), 1)
        reboot = TradingRuntime(var_root=self.temp, use_db=True)
        reboot.detect_uncertain_restart()
        self.assertEqual(len(reboot._audit_pending), 1)
        reboot.step_market_tick(at=self.cutoff + timedelta(minutes=1))
        self.assertFalse(reboot._audit_pending)
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.decision_audit").fetchone(), (2,))

    def test_stage_a_reservation_survives_restart_and_freezes_completed_evaluation(self):
        from trading.runtime import TradingRuntime
        rt = TradingRuntime(var_root=self.temp, use_db=True)
        strategy = rt.strategies[0]
        evidence = {"sessions": ["fixture"], "sha256": "1" * 64}
        days = ["fixture"]
        rt._registry_rows()
        rt._reserve_holdout(strategy, evidence, days)
        reboot = TradingRuntime(var_root=self.temp, use_db=True)
        with self.assertRaisesRegex(ValueError, "reserved"):
            reboot._reserve_holdout(strategy, evidence, days)
        from trading.costs import policy_fingerprint
        report = dict(strategy_id=strategy.strategy_id, strategy_version=strategy.version, parameters=strategy.parameters,
                      policy_sha256=policy_fingerprint(), lifecycle_state="candidate", evidence=evidence,
                      walk_forward={"holdout_sessions": days})
        reboot._persist_strategy_qualification(report)
        with self.assertRaises(ValueError):
            reboot._persist_strategy_qualification(report | {"walk_forward": {}})
        with self.assertRaises(ValueError):
            rt._reserve_holdout(strategy, {"sessions": ["another"]}, ["another"])

    def test_holdout_declaration_is_metadata_only_and_blocks_overlapping_development(self):
        plan, _ = self.holdout_fixture()
        self.assertEqual(self.command("holdout-status")["plans"], [])
        with self.assertRaisesRegex(ValueError, "inspected development"):
            declare_holdout(dict(plan, first_session="2026-03-12"))
        with self.assertRaisesRegex(ValueError, "development data"):
            declare_holdout(dict(plan, dataset_sha256="1"*64))
        manifest = self.temp / "fixture.json"
        manifest.write_text(json.dumps(plan), encoding="utf-8")
        key = self.command("declare-holdout", str(manifest))["plan_sha256"]
        self.assertEqual(declare_holdout(plan), key)
        self.assertEqual(self.command("holdout-status")["plans"][0]["state"], "declared")
        with self.assertRaisesRegex(ValueError, "already reserved"):
            declare_holdout(dict(plan, first_session=plan["last_session"], dataset_sha256="4"*64))
        with self.assertRaisesRegex(ValueError, "Candidate version"):
            declare_holdout(dict(plan, first_session="2026-04-01", last_session="2026-04-02", dataset_sha256="4"*64))
        with patch("trading.catalog.replay_index_prices") as prices, self.assertRaisesRegex(ValueError, "final holdout"):
            catalog.catalog_replay(self.root, date(2026, 3, 16), self.cutoff, 1)
        prices.assert_not_called()
        with self.assertRaisesRegex(ValueError, "final holdout"):
            self.holdout_fixture("new_development", "2026-03-20")
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM trading_audit.strategy_experiment").fetchone(), (1,))

    def test_holdout_rejects_dates_already_registered_in_development(self):
        plan, _ = self.holdout_fixture()
        self.holdout_fixture("later_experiment", plan["last_session"])
        with self.assertRaisesRegex(ValueError, "registered development experiment"):
            declare_holdout(plan)
        with catalog.database() as conn:
            catalog._schema(conn, install=True)
            values = ("FYERS", SYMBOLS["NIFTY"], date(2026, 3, 18), "a"*64, "b"*64)
            catalog._catalog_capture(conn, "c"*64, values, insert=True)
        with self.assertRaisesRegex(ValueError, "cataloged development captures"):
            declare_holdout(dict(plan, last_session="2026-03-19"))
        self.assertEqual(holdout_status()["plans"], [])

    def test_single_holdout_consumption_for_a_frozen_cohort(self):
        plan, _ = self.holdout_fixture()
        other, _ = self.holdout_fixture("another_candidate")
        plan["experiments"] += other["experiments"]
        key = declare_holdout(plan)
        self.assertEqual(declare_holdout(dict(plan, experiments=list(reversed(plan["experiments"])))), key)
        observed = []
        def load(_):
            observed.append(holdout_status()["plans"][0]["state"])
            return b"sealed software fixture"
        def evaluator(frozen, data):
            self.assertEqual(data, b"sealed software fixture")
            return {k: {"status": "insufficient evidence"} for k in frozen["experiments"]}
        def attempt(_):
            try:
                return evaluate_holdout_once(key, load, evaluator)
            except ValueError as exc:
                self.assertIn("already used", str(exc))
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(observed, ["started"])
        completed, = [r for r in results if r]
        saved, = self.command("holdout-status")["plans"]
        self.assertEqual(set(saved["candidate_versions"]), set(plan["experiments"]))
        self.assertEqual((saved["state"], saved["result_sha256"]), ("completed", json_digest(completed)))
        self.assertEqual(declare_holdout(plan), key)
        self.assertIsNone(attempt(0))

    def test_holdout_rechecks_frozen_candidate_before_loading_bytes(self):
        plan, _ = self.holdout_fixture()
        key = declare_holdout(plan)
        with catalog.database() as conn:
            conn.execute("""UPDATE trading_audit.strategy_experiment SET report=report || '{"changed":true}'::jsonb
                            WHERE experiment_sha256=%s""", (plan["experiments"][0],))
        load = Mock()
        with self.assertRaisesRegex(ValueError, "frozen cohort"):
            evaluate_holdout_once(key, load, self.fail)
        load.assert_not_called()
        with catalog.database() as conn:
            self.assertEqual(conn.execute("SELECT started_at FROM trading_audit.holdout_plan").fetchone(), (None,))

    def test_chronological_fixture_scores_are_recorded_once(self):
        from functools import partial
        from tests.test_index_holdout import fixture_input, fixture_plan, frozen_fixture_report
        from trading.index_holdout import score_index_holdout_fixture

        calendar, payload = fixture_input()
        sealed = json.dumps(payload).encode()
        with frozen_fixture_report() as report:
            candidate = catalog.record_strategy_experiment(report)["experiment_sha256"]
            key = declare_holdout(fixture_plan(report, sealed))
            loader = Mock(return_value=sealed)
            scorer = partial(score_index_holdout_fixture, calendar=calendar)
            result = evaluate_holdout_once(key, loader, scorer)
            with self.assertRaisesRegex(ValueError, "already used"):
                evaluate_holdout_once(key, loader, scorer)
            loader.assert_called_once_with(catalog.digest(sealed))
        stored, = holdout_status()["plans"]
        self.assertEqual((stored["state"], stored["result_sha256"]), ("completed", json_digest(result)))
        score = result["evaluations"][candidate]
        self.assertEqual(score["evidence"], "SOFTWARE FIXTURE")
        self.assertEqual(score["scores"]["2026-03-16"][SYMBOLS["NIFTY"]]["all_rows"]["feature_mae"], "0.100000000000")

    def test_recorded_experiment_attempts_survive_failures_interruptions_and_retries(self):
        from tests.test_index_holdout import frozen_fixture_report
        from trading.index_experiment import run_recorded_experiment

        plan, _ = self.holdout_fixture()
        legacy, = plan["experiments"]
        initial = self.command("experiment-attempts")
        self.assertEqual(initial["reports_without_linked_attempt"], [legacy])
        self.assertEqual(initial["attempts"], [])
        with frozen_fixture_report() as report:
            def fail_before_result(root):
                self.assertEqual(self.command("experiment-attempts")["attempts"][-1]["state"], "started")
                raise ValueError("private test diagnostic")

            with patch("trading.index_experiment.run_experiment", side_effect=fail_before_result), \
                    self.assertRaisesRegex(ValueError, "private test diagnostic"):
                run_recorded_experiment(self.root)
            with patch("trading.index_experiment.run_experiment", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                run_recorded_experiment(self.root)
            with patch("trading.index_experiment.run_experiment", return_value=dict(report, entries_enabled=True)), \
                    self.assertRaisesRegex(ValueError, "development only"):
                run_recorded_experiment(self.root)
            first = self.command("index-experiment", "--record")["persistence"]
            second = self.command("index-experiment", "--record")["persistence"]
        self.assertEqual((first["created"], second["created"]), (True, False))
        self.assertNotEqual(first["attempt_id"], second["attempt_id"])
        history = self.command("experiment-attempts")
        self.assertNotIn("private test diagnostic", json.dumps(history))
        self.assertEqual(history["reports_without_linked_attempt"], [legacy])
        attempts = history["attempts"]
        self.assertEqual([a["state"] for a in attempts], ["failed", "started", "failed", "completed", "completed"])
        self.assertEqual([a["failure_phase"] for a in attempts], ["evaluation", None, "recording", None, None])
        self.assertEqual([a["experiment_sha256"] for a in attempts], [None] * 3 + [json_digest(report)] * 2)

    def test_attempt_specification_and_holdout_reservations_are_checked_both_ways(self):
        from tests.test_index_holdout import frozen_fixture_report

        plan, _ = self.holdout_fixture()
        with frozen_fixture_report() as report:
            spec = dict(report["specification"], sessions={plan["first_session"]: "a" * 64})
            attempt = catalog.start_experiment_attempt(spec)
            with self.assertRaisesRegex(ValueError, "open recorded attempt"):
                catalog.record_strategy_experiment(report, attempt_id=attempt)
            with self.assertRaisesRegex(ValueError, "absent"):
                catalog.read_strategy_experiment(json_digest(report))
            catalog.fail_experiment_attempt(attempt, "recording")
            with self.assertRaisesRegex(ValueError, "overlaps a recorded development attempt"):
                declare_holdout(plan)
            day = "2026-04-01"
            declare_holdout(dict(plan, first_session=day, last_session=day))
            with self.assertRaisesRegex(ValueError, "final holdout"):
                catalog.start_experiment_attempt(dict(spec, sessions={day: "b" * 64}))
            self.assertEqual(len(catalog.experiment_attempt_history()["attempts"]), 1)

    def test_inventory_includes_legacy_failed_and_repeated_versions_and_shared_replays(self):
        _, report = self.holdout_fixture()
        spec = report["specification"]
        original = report["specification_sha256"]
        for _ in range(2):
            attempt = catalog.start_experiment_attempt(spec)
            catalog.record_strategy_experiment(report, attempt_id=attempt)
        legacy_plan, legacy = self.holdout_fixture("legacy_variant")
        changed = dict(spec, experiment="uncompleted_variant", research_rows_sha256="3"*64)
        failed = catalog.start_experiment_attempt(changed)
        catalog.fail_experiment_attempt(failed, "evaluation")
        unknown = dict(spec, experiment="untagged_attempt")
        del unknown["research_rows_sha256"]
        catalog.start_experiment_attempt(unknown)
        history = self.command("experiment-attempts")
        self.assertEqual(history["reports_without_linked_attempt"], legacy_plan["experiments"])
        inventory = history["research_inventory"]
        missing, same, different = inventory["by_research_rows"]
        self.assertIsNone(missing["research_rows_sha256"])
        self.assertEqual(missing["versions"][0]["recorded_attempts"]["started"], 1)
        self.assertEqual((same["research_rows_sha256"], same["distinct_specifications"]), ("2"*64, 2))
        versions = {v["specification_sha256"]: v for v in same["versions"]}
        self.assertEqual(versions[original]["repeated_completions"], 1)
        self.assertEqual(versions[original]["report_digests"], [json_digest(report)])
        self.assertEqual(versions[original]["recorded_attempts"], dict(started=0, failed=0, completed=2))
        self.assertEqual(versions[legacy["specification_sha256"]]["recorded_attempts"], dict(started=0, failed=0, completed=0))
        self.assertEqual(different["versions"][0]["recorded_attempts"]["failed"], 1)
        self.assertEqual(different["versions"][0]["report_digests"], [])
        shared, = inventory["shared_session_replays"]
        self.assertEqual(shared["specifications"], sorted([original, legacy["specification_sha256"],
                                                          json_digest(changed), json_digest(unknown)]))
        with catalog.database() as conn:
            conn.execute("UPDATE trading_audit.experiment_attempt SET experiment_sha256=%s WHERE attempt_id=%s",
                         (legacy_plan["experiments"][0], attempt))
        with self.assertRaisesRegex(ValueError, "different specification"):
            catalog.experiment_attempt_history()

    def test_failed_holdout_and_interrupted_reader_are_consumed(self):
        for index, failure in enumerate((ValueError, KeyboardInterrupt, ValueError)):
            plan, _ = self.holdout_fixture("failure_" + str(index))
            day = "2026-03-" + str(16 + index)
            sealed = bytes([index])
            key = declare_holdout(dict(plan, first_session=day, last_session=day, dataset_sha256=catalog.digest(sealed)))
            def reader(_):
                if failure is KeyboardInterrupt:
                    raise KeyboardInterrupt
                return sealed if index == 0 else b"changed"
            scorer = Mock(return_value={})
            with self.assertRaises(failure):
                evaluate_holdout_once(key, reader, scorer)
            self.assertEqual(scorer.call_count, int(index == 0))
            with self.assertRaisesRegex(ValueError, "already used"):
                evaluate_holdout_once(key, reader, self.fail)
        self.assertEqual([r["state"] for r in holdout_status()["plans"]], ["failed", "started", "failed"])

    def test_strategy_experiment_persistence(self):
        metrics = dict(feature_mae="0.002", zero_mae="0.001", prior_mean_mae="0.003", scored_rows=1)
        folds = [
            {
                "evaluation": "2026-03-09",
                "symbols": {
                    "NIFTY": {
                        "all_rows": metrics,
                        "non_overlapping": metrics,
                    }
                },
            }
        ]

        report = dict(
            experiment="test_experiment",
            folds=folds,
            folds_sha256=json_digest(folds),
            evidence="DEVELOPMENT ONLY",
            decision="NO TRADE",
            entries_enabled=False,
        )


        specification = dict(
            experiment=report["experiment"],
            research_rows_sha256="a" * 64,
        )

        report.update(
            specification=specification,
            specification_sha256=json_digest(specification),
            research_rows_sha256="a" * 64,
            reference_folds=folds,
            reference_folds_sha256=json_digest(folds),
            non_overlapping_reference_folds=folds,
            non_overlapping_reference_folds_sha256=json_digest(folds),
        )


        first = catalog.record_strategy_experiment(report)
        second = catalog.record_strategy_experiment(report)

        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(
            first["experiment_sha256"],
            second["experiment_sha256"],
        )
        self.assertEqual(
            first["experiment_sha256"],
            json_digest(report),
        )
        self.assertFalse(first["entries_enabled"])
        args = ("strategy-qualification", first["experiment_sha256"])
        self.assertEqual(self.command(*args, "--history")["assessments"], [])
        assessment = self.command(*args)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT max(version) FROM trading_audit.migration").fetchone(), (4,))
        for _ in range(2):
            self.assertEqual(self.command(*args, "--record"), assessment)
        history = self.command(*args, "--history")["assessments"]
        self.assertEqual(len(history), 1)
        payload = dict(assessment)
        key = payload.pop("qualification_sha256")
        self.assertEqual((history[0]["qualification_sha256"], history[0]["assessment"]), (key, payload))
        with catalog.database() as db:
            db.execute("""UPDATE trading_audit.qualification_assessment SET assessment=assessment || '{"extra":1}'::jsonb
                          WHERE qualification_sha256=%s""", (key,))
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main([*args, "--history"]), 2)
        self.assertIn("digest mismatch", error.getvalue())
        self.assertEqual(
            catalog.read_strategy_experiment(
                first["experiment_sha256"]
            ),
            report,
        )

        with self.assertRaisesRegex(ValueError, "absent"):
            catalog.read_strategy_experiment("0" * 64)

        with catalog.database() as conn:
            conn.execute(
                """UPDATE trading_audit.strategy_experiment
                   SET report = report || '{"modified": true}'::jsonb
                   WHERE experiment_sha256 = %s""",
                (first["experiment_sha256"],),
            )

        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            catalog.read_strategy_experiment(
                first["experiment_sha256"]
            )

        with catalog.database() as conn:
            conn.execute(
                """UPDATE trading_audit.strategy_experiment
                   SET report = report - 'modified'
                   WHERE experiment_sha256 = %s""",
                (first["experiment_sha256"],),
            )

        with catalog.database() as conn:
            rows = conn.execute(
                """SELECT experiment_sha256, report
                   FROM trading_audit.strategy_experiment"""
            ).fetchall()

            versions = conn.execute(
                """SELECT version
                   FROM trading_audit.migration
                   ORDER BY version"""
            ).fetchall()

        self.assertEqual(
            rows,
            [(first["experiment_sha256"], report)],
        )
        self.assertEqual(versions, [(1,), (2,), (3,), (4,), (5,)])

    def test_strategy_experiment_rejects_invalid_reports(self):
        folds = [{"evaluation": "2026-03-09"}]

        report = dict(
            experiment="test_experiment",
            folds=folds,
            folds_sha256=json_digest(folds),
            evidence="DEVELOPMENT ONLY",
            decision="NO TRADE",
            entries_enabled=False,
        )


        specification = dict(
            experiment=report["experiment"],
            research_rows_sha256="a" * 64,
        )

        report.update(
            specification=specification,
            specification_sha256=json_digest(specification),
            research_rows_sha256="a" * 64,
            reference_folds=folds,
            reference_folds_sha256=json_digest(folds),
            non_overlapping_reference_folds=folds,
            non_overlapping_reference_folds_sha256=json_digest(folds),
        )

        for changes in (
            {"entries_enabled": True},
            {"decision": "TRADE"},
            {"evidence": "QUALIFIED"},
            {"folds_sha256": "0" * 64},
            {"folds": []},
            {"specification_sha256": "0" * 64},
            {"reference_folds_sha256": "0" * 64},
            {"non_overlapping_reference_folds_sha256": "0" * 64},
            {"research_rows_sha256": "0" * 64},
            {"experiment": "different_experiment"},
        ):

            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    catalog.record_strategy_experiment(
                        dict(report, **changes)
                    )

    def test_strategy_experiment_migration_upgrade(self):
        with catalog.database() as conn:
            catalog._schema(conn, install=True)

            before = conn.execute(
                """SELECT version, sha256
                   FROM trading_audit.migration
                   ORDER BY version"""
            ).fetchall()

        self.assertEqual(
            [version for version, _ in before],
            [1, 2, 3],
        )

        with catalog.database() as conn:
            catalog._schema(
                conn, install=True, experiments=True
            )

            after = conn.execute(
                """SELECT version, sha256
                   FROM trading_audit.migration
                   ORDER BY version"""
            ).fetchall()

        self.assertEqual(after[:3], before)
        self.assertEqual(after[-1][0], 4)


    def test_strategy_experiment_read_requires_valid_digest(self):
        for invalid in ("", "../experiment", "a" * 63, None):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    catalog.read_strategy_experiment(invalid)

    def test_strategy_experiment_read_does_not_install_migration(self):
        with catalog.database() as conn:
            catalog._schema(conn, install=True)

            before = conn.execute(
                """SELECT version, sha256
                   FROM trading_audit.migration
                   ORDER BY version"""
            ).fetchall()

        with self.assertRaisesRegex(ValueError, "not been initialized"):
            catalog.read_strategy_experiment("a" * 64)

        with catalog.database() as conn:
            after = conn.execute(
                """SELECT version, sha256
                   FROM trading_audit.migration
                   ORDER BY version"""
            ).fetchall()

            exists, = conn.execute(
                """SELECT pg_catalog.to_regclass(
                    'trading_audit.strategy_experiment'
                ) IS NOT NULL"""
            ).fetchone()

        self.assertEqual(before, after)
        self.assertFalse(exists)

    def capture(self, name):
        return save_capture(self.root, HistoryRequest(name, self.day), self.raw)

    def portfolio_fixture(self):
        status = self.command("portfolio-risk-status", "--initialize")
        self.assertTrue(status["uncertain"])
        self.assertIsNone(status["latest_snapshot"])
        d = Decimal
        account = PortfolioSnapshot("a" * 64, self.cutoff, d("50000"), d("50000"), d("0"), d("0"),
                                    d("0"), d("0"), d("0"), 0, 0, 0, pending_exits=0)
        lot = LongLot("BUY CE", 65, d("100"), d("95"), d("112"), d("10"), d("10"), d("10"))
        return PortfolioLedger(), account, lot

    def test_portfolio_serializes_reservations_and_recovers_uncertain_intents(self):
        ledger, account, lot = self.portfolio_fixture()
        symbol = "NSE:NIFTY2631024000CE"
        def reserve(key, source=account, owner=ledger):
            return owner.reserve(key, source.evidence_id, symbol, lot, source.observed_at)
        self.assertEqual(reserve(uuid4())["reasons"], ["fresh reconciliation required"])
        ledger.reconcile(account)
        keys = [uuid4(), uuid4()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(reserve, keys))
        self.assertCountEqual([r["status"] for r in receipts], ["RESERVED", "REJECTED"])
        winner = next(k for k, r in zip(keys, receipts) if r["currently_reserved"])
        self.assertTrue(reserve(winner)["currently_reserved"])
        with self.assertRaisesRegex(ValueError, "different request"):
            ledger.reserve(winner, account.evidence_id, symbol, replace(lot, target=Decimal("113")), account.observed_at)
        new = PortfolioLedger()
        self.assertIn("fresh reconciliation required", reserve(uuid4(), owner=new)["reasons"])
        ledger.mark_uncertain()
        new.reconcile(account)
        self.assertTrue(portfolio_status()["uncertain"])
        update = replace(account, evidence_id="b"*64, observed_at=self.cutoff + timedelta(seconds=1))
        new.reconcile(update)
        self.assertEqual(reserve(uuid4(), update, new)["reasons"], ["entry already reserved"])
        closed = replace(update, evidence_id="c"*64, observed_at=self.cutoff + timedelta(seconds=2))
        with self.assertRaisesRegex(ValueError, "does not match"):
            new.reconcile(closed, resolved_intent=uuid4(), disposition="cancelled")
        with self.assertRaisesRegex(ValueError, "reconciled position"):
            new.reconcile(closed, resolved_intent=winner, disposition="filled")
        new.reconcile(closed, resolved_intent=winner, disposition="cancelled")
        new.reconcile(closed, resolved_intent=winner, disposition="cancelled")
        self.assertFalse(reserve(winner)["currently_reserved"])
        self.assertIn("fresh reconciliation required", reserve(uuid4(), update, new)["reasons"])
        self.assertTrue(reserve(uuid4(), closed, new)["currently_reserved"])
        self.assertFalse(portfolio_status()["entries_enabled"])

    def test_portfolio_marked_losses_daily_rollover_and_persistent_drawdown(self):
        ledger, initial, lot = self.portfolio_fixture()
        def submit(snapshot):
            ledger.reconcile(snapshot)
            return ledger.reserve(uuid4(), snapshot.evidence_id, "NSE:NIFTY2631024000CE", lot, snapshot.observed_at)
        # Entry costs plus a marked loss reach the daily stop at exactly INR 3,000.
        opened = replace(initial, cash=Decimal("40000"), position_value=Decimal("7000"),
                         unrealized=Decimal("-2980"), costs=Decimal("20"), open_positions=1, open_risk=Decimal("1200"))
        blocked = submit(opened)
        self.assertCountEqual(blocked["reasons"], ["daily loss stop", "position or entry pending", "aggregate risk limit", "remaining daily loss limit"])
        rebound = replace(opened, evidence_id="b"*64, observed_at=self.cutoff + timedelta(seconds=1),
                          position_value=Decimal("10000"), unrealized=Decimal("20"))
        self.assertIn("daily loss stop", submit(rebound)["reasons"])
        ledger.reconcile(replace(initial, evidence_id="9"*64, observed_at=self.cutoff.replace(hour=15, minute=30),
                                 realized_gross=Decimal("20"), costs=Decimal("20"), completed_today=1))
        tomorrow = replace(initial, evidence_id="c"*64, observed_at=self.cutoff + timedelta(days=1),
                           realized_gross=Decimal("20"), costs=Decimal("20"), completed_today=3)
        self.assertEqual(submit(tomorrow)["reasons"], ["daily trade limit"])
        loss = replace(tomorrow, evidence_id="d"*64, observed_at=tomorrow.observed_at + timedelta(minutes=1),
                       realized_gross=Decimal("-7480"), cash=Decimal("42500"))
        self.assertIn("drawdown intervention required", submit(loss)["reasons"])
        recovery = replace(tomorrow, evidence_id="e"*64, observed_at=self.cutoff + timedelta(days=2),
                           opening_equity=Decimal("42500"), completed_today=0)
        self.assertEqual(submit(recovery)["reasons"], ["drawdown intervention required"])
        self.assertTrue(portfolio_status()["intervention_required"])
        with self.assertRaisesRegex(ValueError, "regressed"):
            ledger.reconcile(loss)
        with self.assertRaisesRegex(ValueError, "different contents"):
            ledger.reconcile(replace(recovery, completed_today=2))
        with self.assertRaisesRegex(ValueError, "disagree"):
            ledger.reconcile(replace(recovery, cash=Decimal("99999")))

    def test_portfolio_fill_reconciliation_holds_position_and_counts_closed_trades(self):
        ledger, account, lot = self.portfolio_fixture()
        symbol = "NSE:NIFTY2631024000CE"
        ledger.reconcile(account)
        key = uuid4()
        self.assertTrue(ledger.reserve(key, account.evidence_id, symbol, lot, account.observed_at)["currently_reserved"])
        pending = replace(account, evidence_id="b"*64, observed_at=self.cutoff + timedelta(seconds=1), pending_entries=1)
        ledger.reconcile(pending)
        opened = replace(pending, evidence_id="c"*64, observed_at=self.cutoff + timedelta(seconds=2),
                         cash=Decimal("43490"), position_value=Decimal("6500"), costs=Decimal("10"),
                         open_positions=1, pending_entries=0, open_risk=Decimal("345"))
        ledger.reconcile(opened, resolved_intent=key, disposition="filled")
        self.assertIsNone(portfolio_status()["active_reservation"])
        self.assertIn("position or entry pending", ledger.reserve(uuid4(), opened.evidence_id, symbol, lot,
                                                                opened.observed_at)["reasons"])
        closed = replace(account, evidence_id="d"*64, observed_at=self.cutoff + timedelta(seconds=3),
                         realized_gross=Decimal("100"), costs=Decimal("20"), cash=Decimal("50080"), completed_today=1)
        ledger.reconcile(closed)
        with self.assertRaisesRegex(ValueError, "trade count"):
            ledger.reconcile(replace(closed, evidence_id="e"*64, observed_at=closed.observed_at + timedelta(seconds=1),
                                     completed_today=0))
        self.assertTrue(portfolio_status()["uncertain"])
        ledger.reconcile(closed)
        self.assertIn("fresh reconciliation required", ledger.reserve(uuid4(), closed.evidence_id, symbol, lot,
                                                                      closed.observed_at)["reasons"])
        self.assertEqual(portfolio_status()["latest_snapshot"]["equity"], "50080")

    def test_remaining_realized_loss_allowances_protect_reservations(self):
        ledger, account, lot = self.portfolio_fixture()
        symbol = "NSE:NIFTY2631024000CE"
        for i, (opening, equity, reason) in enumerate(((50000, 47344, "remaining daily loss limit"),
                                                       (43100, 42844, "remaining baseline drawdown limit"))):
            current = replace(account, cash=Decimal(equity), opening_equity=Decimal(opening),
                              realized_gross=Decimal(equity-50000), evidence_id=str(i+1)*64,
                              observed_at=self.cutoff + timedelta(days=i))
            ledger.reconcile(current)
            self.assertIn(reason, ledger.reserve(uuid4(), current.evidence_id, symbol, lot,
                                                  current.observed_at)["reasons"])

    def test_portfolio_cash_and_size_specific_costs(self):
        ledger, account, lot = self.portfolio_fixture()
        symbol = "NSE:NIFTY2631024000CE"
        # Equity is still above the intervention line. Cash cannot purchase this entire lot.
        smaller = replace(account, cash=Decimal("46000"), realized_gross=Decimal("-4000"), opening_equity=Decimal("46000"))
        ledger.reconcile(smaller)
        expensive = replace(lot, entry=Decimal("710"), stop=Decimal("705"), target=Decimal("722"))
        self.assertEqual(ledger.reserve(uuid4(), smaller.evidence_id, symbol, expensive,
                                        smaller.observed_at)["reasons"], ["insufficient cash"])
        self.assertIn("proposed quantity exceeds policy", ledger.reserve(uuid4(), smaller.evidence_id, symbol,
                      lot, smaller.observed_at, lots=5)["reasons"])
        priced = replace(lot, stop=Decimal("97"), entry_friction=Decimal("25"), stop_exit_friction=Decimal("20"))
        result = ledger.reserve(uuid4(), smaller.evidence_id, symbol, priced, smaller.observed_at, lots=2)
        self.assertTrue(result["currently_reserved"])
        self.assertEqual(result["sizing"]["planned_loss_inr"], "435")
        self.assertEqual(result["sizing"]["capital_required_inr"], "13025")
        self.assertEqual(result["sizing"]["net_reward_inr"], "1525")
        for invalid in (0, True, 1.5):
            with self.assertRaisesRegex(ValueError, "whole number"):
                ledger.reserve(uuid4(), smaller.evidence_id, symbol, priced, smaller.observed_at, lots=invalid)

    def test_session_close_preserves_uncertain_orders_and_requires_fresh_flat_evidence(self):
        ledger, account, lot = self.portfolio_fixture()
        end = self.cutoff.replace(hour=15, minute=30)
        before = replace(account, observed_at=end - timedelta(microseconds=1))
        ledger.reconcile(before)
        symbol = "NSE:NIFTY2631024000CE"
        key = uuid4()
        self.assertTrue(ledger.reserve(key, before.evidence_id, symbol, lot, before.observed_at)["currently_reserved"])
        self.assertEqual(self.command("portfolio-close-report", str(self.day), expected_code=1)["observations"], [])
        closing = replace(account, evidence_id="b"*64, observed_at=end, pending_exits=None)
        ledger.reconcile(closing)
        report = self.command("portfolio-close-report", str(self.day), expected_code=1)
        self.assertEqual(report["observations"][0]["reasons"], ["exit order state unknown", "unresolved reservation"])
        self.assertIn("outside reviewed F&O trading session", ledger.reserve(uuid4(), closing.evidence_id, symbol,
                                                                            lot, end)["reasons"])
        later = replace(closing, evidence_id="c"*64, observed_at=end + timedelta(minutes=1), pending_exits=1)
        ledger.reconcile(later, resolved_intent=key, disposition="cancelled")
        report = self.command("portfolio-close-report", str(self.day), expected_code=1)
        self.assertEqual(report["observations"][-1]["reasons"], ["pending exit"])
        clean = replace(later, evidence_id="d"*64, observed_at=end + timedelta(minutes=2), pending_exits=0)
        ledger.reconcile(clean)
        ledger.reconcile(clean)
        report = self.command("portfolio-close-report", str(self.day))
        self.assertEqual(len(report["observations"]), 3)
        self.assertEqual(report["status"], "flat at observation")
        self.assertFalse(report["close_review_required"])

    def test_open_position_at_close_persists_across_rollover(self):
        ledger, account, lot = self.portfolio_fixture()
        at_close = replace(account, cash=Decimal("49900"), position_value=Decimal("100"), open_positions=1,
                           observed_at=self.cutoff.replace(hour=15, minute=30))
        ledger.reconcile(at_close)
        self.assertTrue(self.command("portfolio-close-report", str(self.day), expected_code=1)["close_review_required"])
        tomorrow = replace(account, evidence_id="b"*64, observed_at=self.cutoff + timedelta(days=1))
        ledger.reconcile(tomorrow)
        self.assertTrue(portfolio_status()["close_review_required"])
        self.assertIn("prior session exposure requires review", ledger.reserve(uuid4(), tomorrow.evidence_id,
                      "NSE:NIFTY2631024000CE", lot, tomorrow.observed_at)["reasons"])

    def test_rollover_with_unresolved_order_cannot_certify_previous_close(self):
        ledger, account, lot = self.portfolio_fixture()
        ledger.reconcile(replace(account, pending_entries=1))
        next_day = replace(account, evidence_id="b"*64, observed_at=self.cutoff + timedelta(days=1))
        ledger.reconcile(next_day)
        result = ledger.reserve(uuid4(), next_day.evidence_id, "NSE:NIFTY2631024000CE", lot, next_day.observed_at)
        self.assertEqual(result["reasons"], ["prior session exposure requires review"])
        report = self.command("portfolio-close-report", str(self.day), expected_code=1)
        self.assertEqual(report["observations"], [])

    def fresh_database(self):
        name = "trading_test_" + uuid4().hex
        self.admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.addCleanup(self.admin.execute, sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        return name

    def command(self, *args, expected_code=0):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--archive", str(self.root), *args]), expected_code)
        return json.loads(out.getvalue())

    def test_pinned_sessions_across_weekend(self):
        friday = self.day - timedelta(days=3)
        data = json.loads(self.raw)
        for row in data["candles"]:
            row[0] -= 3 * 86400
        for name in SYMBOLS:
            save_capture(self.root, HistoryRequest(name, friday), json.dumps(data).encode())
        monday_close = self.cutoff.replace(hour=15, minute=30)
        friday_close = monday_close - timedelta(days=3)
        first = catalog.catalog_replay(self.root, friday, friday_close, 1)
        second = catalog.catalog_replay(self.root, self.day, monday_close, 1)
        ids = [second["replay_id"], first["replay_id"]]

        def replay(cutoff):
            return self.command("replay-catalog-sessions", *ids, "--as-of", cutoff.isoformat())

        friday_done = replay(friday_close)
        self.assertEqual(friday_done["events_sha256"], first["events_sha256"])
        self.assertEqual(friday_done["event_count"], 750)
        monday_first_close = self.cutoff.replace(minute=16)
        for cutoff in (friday_close + timedelta(days=1), friday_close + timedelta(days=2),
                       monday_first_close - timedelta(microseconds=1)):
            self.assertEqual(replay(cutoff)["events"], friday_done["events"])
        monday_started = replay(monday_first_close)
        self.assertEqual(monday_started["events"][:750], friday_done["events"])
        self.assertEqual([e["symbol"] for e in monday_started["events"][750:]], sorted(SYMBOLS.values()))
        full = replay(monday_close)
        self.assertEqual([s["events_sha256"] for s in full["sessions"]], [first["events_sha256"], second["events_sha256"]])
        self.assertEqual(full["events"][:752], monday_started["events"])
        keys = [(e["available_at_utc"], e["symbol"]) for e in full["events"]]
        self.assertEqual(len(keys), 1500)
        self.assertEqual(keys, sorted(set(keys)))
        self.assertFalse(full["entries_enabled"])
        five = catalog.catalog_replay(self.root, friday, friday_close, 5)
        with self.assertRaisesRegex(ValueError, "same bar duration"):
            catalog.replay_catalog_sessions(self.root, [five["replay_id"], second["replay_id"]], monday_close)

    def test_pinned_session_limits_and_incompatible_inputs(self):
        short = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        later = self.cutoff + timedelta(minutes=10)
        full = catalog.catalog_replay(self.root, self.day, later, 1)
        with self.assertRaisesRegex(ValueError, "one pinned replay"):
            catalog.replay_catalog_sessions(self.root, [short["replay_id"], full["replay_id"]], later)
        result = catalog.replay_catalog_sessions(self.root, [short["replay_id"]], later)
        self.assertEqual(result["events_sha256"], short["events_sha256"])
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            catalog.replay_catalog_sessions(self.root, [short["replay_id"]], later.replace(tzinfo=None))
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_replay SET events_sha256=%s WHERE replay_id=%s",
                       ("0" * 64, short["replay_id"]))
        with self.assertRaisesRegex(ValueError, "ordered events"):
            catalog.replay_catalog_sessions(self.root, [short["replay_id"]], self.cutoff.replace(hour=8))

    def test_reconciliation_preserves_distinct_receipts_and_reports_directory_loss(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 5)
        captures = original["captures"]
        pinned = captures[SYMBOLS["NIFTY"]]["capture_id"]
        with patch.dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on"):
            audit = self.command("reconcile-index-archive")
            self.assertEqual(audit["matched"], sorted(cap["capture_id"] for cap in captures.values()))
            self.assertEqual(audit["equivalent_receipts"], [])
            self.assertTrue(audit["catalog_matches_archive"])
            copy = save_capture(self.root, HistoryRequest("NIFTY", self.day), self.raw + b"\n")["capture_id"]
            audit = self.command("reconcile-index-archive", expected_code=1)
            self.assertEqual([row["capture_id"] for row in audit["uncataloged"]], [copy])
            self.assertEqual(audit["equivalent_receipts"][0]["capture_ids"], sorted([copy, pinned]))
            self.assertEqual(audit["missing_registered"], [])
            (self.root / pinned).rename(self.temp / "held")
            audit = self.command("reconcile-index-archive", expected_code=1)
            self.assertEqual(audit["missing_registered"], [pinned])
            self.assertEqual(audit["equivalent_receipts"], [])
            self.assertEqual(audit["registered_count"], 2)
            self.assertEqual(audit["uncataloged"][0]["capture_id"], copy)
            self.root.rename(self.temp / "offline")
            audit = self.command("reconcile-index-archive", expected_code=1)
            self.assertEqual(audit["missing_registered"], sorted(cap["capture_id"] for cap in captures.values()))
            self.assertEqual(audit["archive_issues"], [{"issue": "archive root missing"}])

    def test_individual_registration_concurrent_first_import_and_retries(self):
        isolated = self.temp / "nifty_only"
        query = HistoryRequest("NIFTY", self.day)
        keys = [save_capture(isolated, query, raw)["capture_id"] for raw in (self.raw, self.raw + b"\n")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda key: catalog.register_index_capture(isolated, key), keys * 2))
        for key in keys:
            self.assertCountEqual([r["created"] for r in results if r["capture_id"] == key], [True, False])
        self.assertTrue(catalog.reconcile_index_archive(isolated)["catalog_matches_archive"])
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (0,))

    def test_individual_registration_preserves_the_existing_replay(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        key = self.capture("NIFTY")["capture_id"]
        first = self.command("register-index-capture", key)
        self.assertTrue(first["created"])
        self.assertEqual(self.command("register-index-capture", key), {**first, "created": False})
        self.assertEqual(self.command("verify-catalog-replay", original["replay_id"]), original)
        self.assertEqual(self.command("reconcile-index-archive")["registered_count"], 3)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (1,))

    def test_individual_registration_rejects_conflicts_corruption_and_missing_peers(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        pinned = original["captures"][SYMBOLS["NIFTY"]]["capture_id"]
        key = self.capture("NIFTY")["capture_id"]
        query = HistoryRequest("NIFTY", self.day)
        data = json.loads(self.raw)
        data["candles"][0][-1] += 1
        revised = save_capture(self.root, query, json.dumps(data).encode())["capture_id"]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            catalog.register_index_capture(self.root, key)
        (self.root / revised).rename(self.temp / "different")
        (self.root / pinned).rename(self.temp / "held")
        with self.assertRaisesRegex(ValueError, "absent"):
            catalog.register_index_capture(self.root, key)
        (self.temp / "held").rename(self.root / pinned)
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_capture SET raw_sha256=%s WHERE capture_id=%s", ("0"*64, pinned))
        with self.assertRaisesRegex(ValueError, "disagrees"):
            catalog.register_index_capture(self.root, key)
        (self.root / key / "response.bin").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "corrupt"):
            catalog.register_index_capture(self.root, key)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (2,))

    def test_individual_registration_requires_full_observed_calendar_grid(self):
        for i, candles in enumerate(([], json.loads(self.raw)["candles"][1:])):
            root = self.temp / str(i)
            capture = save_capture(root, HistoryRequest("NIFTY", self.day),
                                   json.dumps(dict(s="ok", candles=candles)).encode())
            with self.assertRaisesRegex(ValueError, "complete observed"):
                catalog.register_index_capture(root, capture["capture_id"])
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT to_regnamespace('trading_audit')").fetchone(), (None,))

    def test_reconciliation_distinguishes_bad_bytes_metadata_and_uncataloged_quality(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        nifty, bank = (original["captures"][s]["capture_id"] for s in catalog.INDEX_ORDER)
        (self.root / nifty / "candles.parquet").write_bytes(b"damaged")
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_capture SET symbol=%s, raw_sha256=%s WHERE capture_id=%s",
                       ("wrong", "0" * 64, bank))
        bad = self.capture("NIFTY")["capture_id"]
        (self.root / bad / "request.json").write_bytes(b"damaged")
        empty = save_capture(self.root, HistoryRequest("BANKNIFTY", self.day), b'{"s":"ok","candles":[]}')["capture_id"]
        (self.root / ".pending-interrupted").mkdir()
        audit = self.command("reconcile-index-archive", expected_code=1)
        self.assertEqual(audit["matched"], [])
        self.assertEqual(audit["missing_registered"], [])
        changed = {row["capture_id"]: row for row in audit["changed_registered"]}
        self.assertEqual(changed[nifty]["issue"], "unreadable or corrupt capture")
        self.assertEqual(changed[bank]["fields"], ["symbol", "raw_sha256"])
        self.assertEqual(audit["uncataloged"], [dict(capture_id=empty, provider="FYERS", symbol=SYMBOLS["BANKNIFTY"],
                                                     session_date=self.day.isoformat(), quality="empty", rows=0)])
        self.assertCountEqual(audit["archive_issues"], [dict(issue="incomplete capture"),
                                                       dict(capture_id=bad, issue="unreadable or corrupt capture")])

    def test_import_and_replay_retain_pinned_evidence(self):
        args = ["catalog-index-replay", self.day.isoformat(), "--as-of", self.cutoff.isoformat(), "--bar-minutes", "5"]
        first = self.command(*args)
        self.assertEqual(first["event_count"], 2)
        self.assertEqual(self.command(*args), first)
        self.capture("NIFTY")
        self.assertEqual(self.command("verify-catalog-replay", first["replay_id"]), first)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (1,))
        # Removing the pinned input must fail even with an equivalent receipt on disk.
        pinned = first["captures"][SYMBOLS["NIFTY"]]["capture_id"]
        (self.root / pinned).rename(self.temp / "held")
        with self.assertRaisesRegex(ValueError, "Pinned index capture"):
            catalog.verify_catalog_replay(self.root, first["replay_id"])

    def test_concurrent_first_import_and_event_conflict(self):
        def run():
            return catalog.catalog_replay(self.root, self.day, self.cutoff, 1)

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = [pool.submit(run) for _ in range(2)]
            first, second = (future.result() for future in receipts)
        self.assertEqual(first, second)
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_replay SET events_sha256 = %s", ("0"*64,))
        with self.assertRaisesRegex(ValueError, "ordered events"):
            run()
        with self.assertRaisesRegex(ValueError, "ordered events"):
            catalog.verify_catalog_replay(self.root, first["replay_id"])

    def test_recover_only_pinned_inputs_without_source(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 5)
        extra = self.capture("NIFTY")["capture_id"]
        bundle, target = self.temp / "backup", self.temp / "restored"
        backup = self.command("backup-index-replay", original["replay_id"], str(bundle))
        self.assertFalse((bundle / "history" / extra).exists())
        self.root.rename(self.temp / "original_offline")
        with patch.dict(os.environ, PGDATABASE=self.fresh_database()):
            args = ["restore-index-replay", str(bundle), backup["backup_sha256"], str(target)]
            restored = self.command(*args)
            self.assertEqual(self.command(*args), restored)
            bundle.rename(self.temp / "backup_offline")
            self.assertEqual(catalog.verify_catalog_replay(target, original["replay_id"]), original)
            self.assertEqual({k: restored[k] for k in original}, original)
            with catalog.database() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (2,))
                self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (1,))

    def test_damaged_backup_rejected_before_publication(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        bundle, target = self.temp / "backup", self.temp / "restored"
        backup_hash = recovery.backup_replay(self.root, original["replay_id"], bundle)["backup_sha256"]
        folder = next((bundle / "history").iterdir())
        with patch.dict(os.environ, PGDATABASE=self.fresh_database()):
            for filename in recovery.FILES:
                path = folder / filename
                content = path.read_bytes()
                for damage in ("missing", "changed"):
                    with self.subTest(filename=filename, damage=damage):
                        if damage == "missing":
                            path.rename(self.temp / "held")
                        else:
                            path.write_bytes(content + b"changed")
                        with self.assertRaisesRegex(ValueError, "inventory|checksum"):
                            recovery.restore_replay(bundle, backup_hash, target)
                        if damage == "missing":
                            (self.temp / "held").rename(path)
                        else:
                            path.write_bytes(content)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                recovery.restore_replay(bundle, "0" * 64, target)
            self.assertFalse(target.exists())
            target.mkdir()
            sentinel = target / "existing.txt"
            sentinel.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "inventory"):
                recovery.restore_replay(bundle, backup_hash, target)
            self.assertEqual(sentinel.read_bytes(), b"keep")
            with catalog.database() as db:
                self.assertEqual(db.execute("SELECT to_regnamespace('trading_audit')").fetchone(), (None,))

    def test_v1_catalog_upgrade_and_idempotent_offline_decision(self):
        with catalog.database() as db:
            db.execute("CREATE SCHEMA trading_audit")
            db.execute("CREATE TABLE trading_audit.migration (version integer PRIMARY KEY, sha256 text NOT NULL)")
            sql = catalog.MIGRATION.read_text(encoding="utf-8")
            db.execute(sql)
            db.execute("INSERT INTO trading_audit.migration VALUES (1, %s)", (catalog.digest(sql.encode()),))
            catalog._schema(db, install=False)
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.migration").fetchone(), (1,))
        replay = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.migration").fetchone(), (1,))
        self.assertFalse(self.command("portfolio-close-report", str(self.day), expected_code=1)["ledger_initialized"])
        report = dict(decision="NO TRADE", evidence="DEVELOPMENT ONLY", entries_enabled=False,
                      sessions=[dict(replay_id=replay["replay_id"])])
        key = catalog.json_digest(report)
        for _ in range(2):
            catalog.record_offline_decision(dict(report, decision_sha256=key))
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT decision_sha256, report FROM trading_audit.offline_decision").fetchall(),
                             [(key, report)])
        with self.assertRaisesRegex(ValueError, "digest"):
            catalog.record_offline_decision(dict(report, entries_enabled=True, decision_sha256=key))
        report["entries_enabled"] = True
        with self.assertRaisesRegex(ValueError, "23514"):
            catalog.record_offline_decision(dict(report, decision_sha256=catalog.json_digest(report)))

    def test_rollback_and_migration_history_checks(self):
        broken = self.temp / "broken.sql"
        broken.write_text(catalog.MIGRATION.read_text() + "\nSELECT 1/0;", encoding="utf-8")
        with patch.object(catalog, "MIGRATION", broken):
            with self.assertRaisesRegex(ValueError, "22012"), catalog.database() as db:
                catalog._schema(db, install=True)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT to_regnamespace('trading_audit')").fetchone(), (None,))
            catalog._schema(db, install=True)
            db.execute("ALTER TABLE trading_audit.index_replay ADD CHECK (event_count = 0)")
        with self.assertRaisesRegex(ValueError, "23514"):
            catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (0,))
            db.execute("UPDATE trading_audit.migration SET sha256 = 'changed'")
        with self.assertRaisesRegex(ValueError, "migration version or checksum"):
            catalog.catalog_replay(self.root, self.day, self.cutoff, 1)

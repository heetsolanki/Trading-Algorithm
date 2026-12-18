"""Focused automated tests for Telegram Bot supervision, notifications, security, and EOD reporting."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import requests

from trading.dashboard import DashboardState
from trading.execution import MegaBullClient, PaperExecutionManager
from trading.history import IST, SYMBOLS
from trading.live_data import FyersLiveClient
from trading.reporting import build_eod_report, export_eod_evidence_json, export_eod_trades_csv
from trading.runtime import TradingRuntime
from trading.telegram import TelegramBotClient, TelegramClientError, TelegramConfig, TelegramService


SECRET_TOKEN = "123456:TEST_BOT_SECRET_TOKEN_DO_NOT_LEAK"


class FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeTelegramSession:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.messages: list[str] = []
        self.documents: list[tuple[str, bytes, str]] = []
        self.fail_sequence: list[Exception | FakeResponse] = []

    def post(self, url, json=None, data=None, files=None, timeout=None):
        method = url.rsplit("/", 1)[-1]
        self.calls.append((method, {"json": json, "data": data, "files": files}))
        if self.fail_sequence:
            nxt = self.fail_sequence.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        if method == "sendMessage":
            self.messages.append((json or {}).get("text", ""))
            return FakeResponse(200, {"ok": True, "result": {"message_id": len(self.messages)}})
        if method == "sendDocument":
            fname, content = files["document"]
            self.documents.append((fname, content, (data or {}).get("caption", "")))
            return FakeResponse(200, {"ok": True, "result": {"message_id": 999}})
        if method == "getMe":
            return FakeResponse(200, {"ok": True, "result": {"username": "test_trading_bot"}})
        if method == "getUpdates":
            return FakeResponse(200, {"ok": True, "result": []})
        return FakeResponse(404, {"ok": False, "error_code": 404, "description": "not found"})


def _make_update(update_id: int, text: str, *, user_id: int = 111, chat_id: int = 222,
                 chat_type: str = "private", msg_date: int | None = None) -> dict:
    ts = int(datetime.now(timezone.utc).timestamp()) if msg_date is None else msg_date
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": ts,
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": user_id, "is_bot": False},
            "text": text,
        },
    }


class TelegramIntegrationTests(unittest.TestCase):
    def _build_env(self, tmp: Path):
        class OkFyersSDK:
            def quotes(self, data=None):
                return {"s": "ok", "d": [{"n": SYMBOLS["NIFTY"], "v": {"lp": 24100.0}}]}

        def mb_transport(method, path, key, body):
            if path == "/api/order/my":
                return 200, b'{"open":[],"executed":[]}'
            if path == "/api/position/my":
                return 200, b"[]"
            return 200, b"{}"

        mb = MegaBullClient("mb-test-key", transport=mb_transport)
        mgr = PaperExecutionManager(mb)
        rt = TradingRuntime(
            mode="shadow",
            fyers_client=FyersLiveClient(sdk_client=OkFyersSDK()),
            execution_manager=mgr,
            var_root=tmp,
            use_db=False,
        )
        state = DashboardState(rt, archive_root=tmp / "history")
        state.refresh_connectivity(reload_env=False)
        sess = FakeTelegramSession()
        cfg = TelegramConfig(enabled=True, valid=True, bot_token=SECRET_TOKEN, chat_id=222, allowed_user_id=111)
        client = TelegramBotClient(SECRET_TOKEN, session=sess)
        svc = TelegramService(state, config=cfg, client=client)
        rt.on_tick_event = svc.notify_tick_events
        rt.on_risk_event = svc.observe_risk_state
        rt.on_eod_report = svc.notify_eod_report
        mgr.on_trade_event = svc.notify_trade_event
        return rt, mgr, state, svc, sess

    def test_disabled_and_invalid_configurations_fail_safely(self):
        off = TelegramConfig.from_env({"TELEGRAM_ENABLED": "false"})
        self.assertFalse(off.enabled)
        self.assertTrue(off.valid)

        bad_group = TelegramConfig.from_env({
            "TELEGRAM_ENABLED": "true",
            "TELEGRAM_BOT_TOKEN": SECRET_TOKEN,
            "TELEGRAM_CHAT_ID": "-10012345",
            "TELEGRAM_ALLOWED_USER_ID": "111",
        })
        self.assertFalse(bad_group.valid)
        self.assertNotIn(SECRET_TOKEN, bad_group.error or "")

        missing_tok = TelegramConfig.from_env({"TELEGRAM_ENABLED": "true"})
        self.assertFalse(missing_tok.valid)

        with tempfile.TemporaryDirectory() as tmp:
            rt = TradingRuntime(mode="shadow", var_root=Path(tmp), use_db=False)
            st = DashboardState(rt, archive_root=Path(tmp) / "history")
            svc = TelegramService(st, config=bad_group)
            self.assertFalse(svc.start())
            self.assertFalse(svc.active)

    def test_explicit_flat_recovery_through_shared_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, mgr, state, service, _ = self._build_env(Path(tmp))
            rt.emergency_shutdown()
            prompt = service.handle_update(_make_update(1, "/recover"))
            self.assertTrue(rt.state.emergency_stop)
            code = prompt.split("/confirm ")[1].split()[0]
            reply = service.handle_update(_make_update(2, f"/confirm {code}"))
            self.assertIn("succeeded", reply)
            self.assertFalse(rt.state.emergency_stop)
            self.assertTrue(rt.state.paused)
            self.assertIn("Broker observation", service.handle_update(_make_update(3, "/reconciliation")))
            self.assertEqual(state.paper_trading()["last_account_observation"]["outstanding_ids"], [])

    def test_authorization_replay_expiry_and_two_step_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, mgr, state, svc, sess = self._build_env(Path(tmp))

            # Reject unauthorized user, wrong chat, and group chat.
            self.assertIsNone(svc.handle_update(_make_update(1, "/status", user_id=999)))
            self.assertIsNone(svc.handle_update(_make_update(2, "/status", chat_id=888)))
            self.assertIsNone(svc.handle_update(_make_update(3, "/status", chat_type="group")))

            # Reject duplicate update_id and stale/expired command.
            self.assertIsNotNone(svc.handle_update(_make_update(4, "/status")))
            self.assertIsNone(svc.handle_update(_make_update(4, "/status")))
            old_ts = int(datetime.now(timezone.utc).timestamp()) - 500
            stale_reply = svc.handle_update(_make_update(5, "/status", msg_date=old_ts))
            self.assertIn("expired", stale_reply.lower())

            # All read-only commands work and respect existing state.
            for idx, cmd in enumerate(("/start", "/help", "/status", "/market", "/strategy", "/positions", "/pnl", "/trades", "/risk", "/research", "/report"), start=10):
                out = svc.handle_update(_make_update(idx, cmd))
                self.assertIsNotNone(out, msg=f"Command {cmd} returned None")

            # Sensitive controls require confirmation (/pause -> /confirm -> /resume -> /emergency).
            p_prompt = svc.handle_update(_make_update(30, "/pause"))
            self.assertIn("/confirm ", p_prompt)
            self.assertFalse(rt.state.paused)
            code = p_prompt.split("/confirm ")[1].split()[0]
            p_done = svc.handle_update(_make_update(31, f"/confirm {code}"))
            self.assertTrue(rt.state.paused)
            self.assertIn("succeeded", p_done.lower())

            # Replay same confirmation code fails.
            self.assertIn("invalid", svc.handle_update(_make_update(32, f"/confirm {code}")).lower())

            # Resume via confirmation.
            r_prompt = svc.handle_update(_make_update(33, "/resume"))
            r_code = r_prompt.split("/confirm ")[1].split()[0]
            svc.handle_update(_make_update(34, f"/confirm {r_code}"))
            self.assertFalse(rt.state.paused)

            # Emergency stop requires confirmation and accurately reports open position if unliquidated.
            from trading.execution import TrackedPosition
            mgr.active_position = TrackedPosition(
                intent_id="intent-1", strategy_id="mtf_momentum_v1", strategy_version="1.0.0",
                option_symbol="NSE:NIFTY2631024100CE", instrument_token="45001", underlying="NIFTY",
                side="CE", units=65, entry_order_id=101, entry_price=Decimal("45.00"),
                stop_price=Decimal("39.00"), target_price=Decimal("60.00"),
                planned_loss_inr=Decimal("450.00"), entry_costs_inr=Decimal("30.00"),
                opened_at_utc=datetime.now(timezone.utc).isoformat(), regime="trending_up", status="OPEN",
            )
            e_prompt = svc.handle_update(_make_update(35, "/emergency"))
            e_code = e_prompt.split("/confirm ")[1].split()[0]
            e_done = svc.handle_update(_make_update(36, f"/confirm {e_code}"))
            self.assertTrue(rt.state.emergency_stop)
            self.assertIn("REMAINS OPEN", e_done)
            svc.flush_once()

    def test_notifications_dedup_trade_lifecycle_and_connectivity_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, mgr, state, svc, sess = self._build_env(Path(tmp))

            # Startup notification (without hitting external Postgres in unit test).
            import os
            with patch.dict(os.environ, {"PGDATABASE": ""}):
                svc.notify_startup()
            svc.flush_once()
            self.assertTrue(any("[APPLICATION STARTUP]" in m for m in sess.messages))
            self.assertFalse(any(SECRET_TOKEN in m for m in sess.messages))

            # Market open & close transitions.
            svc.observe_market_phase(datetime(2026, 3, 9, 9, 10, tzinfo=IST))
            svc.observe_market_phase(datetime(2026, 3, 9, 9, 16, tzinfo=IST))
            svc.observe_market_phase(datetime(2026, 3, 9, 15, 31, tzinfo=IST))
            svc.flush_once()
            self.assertTrue(any("[MARKET OPENING]" in m for m in sess.messages))
            self.assertTrue(any("[MARKET CLOSING]" in m for m in sess.messages))

            # Signal deduplication across identical ticks.
            sample_audit = {
                "as_of_utc": "2026-03-09T05:00:00+00:00",
                "mode": "shadow",
                "decision": "NO TRADE",
                "blockers": ["missing_verified_option_chain"],
                "signals_considered": [{
                    "strategy_id": "mtf_momentum_v1", "strategy_version": "1.0.0",
                    "underlying": "NIFTY", "side": "CE", "confidence": 0.72, "uncertainty": 0.2,
                    "regime": "trending_up", "rationale": "MTF aligned", "features": {"rsi5": 61.0}, "parameters": {"min_score": 0.3},
                }],
                "rejected_alternatives": [{"strategy_id": "mtf_momentum_v1", "reason": "missing_verified_option_chain"}],
                "selected_opportunity": None,
            }
            svc.notify_tick_events(sample_audit)
            svc.notify_tick_events(sample_audit)
            svc.flush_once()
            sig_msgs = [m for m in sess.messages if "[STRATEGY CONDITIONS MET]" in m]
            rej_msgs = [m for m in sess.messages if "[TRADE REJECTION]" in m]
            self.assertEqual(len(sig_msgs), 1)
            self.assertEqual(len(rej_msgs), 1)

            # Trade lifecycle events: submitted, rejected, partial, confirmed entry, confirmed exit.
            svc.notify_trade_event({"event_type": "ORDER_SUBMITTED", "intent_id": "i1", "order_id": 1, "strategy_id": "s1", "strategy_version": "1.0", "option_symbol": "NSE:TEST", "underlying": "NIFTY", "side": "CE", "units": 65, "price": "45.00"})
            svc.notify_trade_event({"event_type": "ORDER_REJECTED", "intent_id": "i2", "order_id": 2, "option_symbol": "NSE:TEST", "broker_status": "REJECTED"})
            svc.notify_trade_event({"event_type": "PARTIAL_OR_UNCERTAIN_FILL", "intent_id": "i3", "order_id": 3, "expected_qty": 65, "filled_qty": 30})
            svc.notify_trade_event({"event_type": "ENTRY_CONFIRMED", "intent_id": "i1", "order_id": 1, "strategy_id": "s1", "strategy_version": "1.0", "option_symbol": "NSE:TEST", "underlying": "NIFTY", "side": "CE", "units": 65, "entry_price": "45.00", "stop_price": "39.00", "target_price": "60.00", "opened_at_utc": "2026-03-09T05:00:00+00:00"})
            svc.notify_trade_event({"event_type": "EXIT_CONFIRMED", "daily_realized_pnl_inr": "850.00", "trade": {"intent_id": "i1", "strategy_id": "s1", "strategy_version": "1.0", "option_symbol": "NSE:TEST", "entry_price": "45.00", "exit_price": "60.00", "opened_at_utc": "2026-03-09T05:00:00+00:00", "closed_at_utc": "2026-03-09T05:20:00+00:00", "units": 65, "exit_reason": "target", "gross_pnl_inr": "975.00", "costs_inr": "125.00", "net_pnl_inr": "850.00"}})
            svc.flush_once()
            self.assertTrue(any("PAPER ORDER SUBMITTED" in m for m in sess.messages))
            self.assertTrue(any("PAPER ORDER REJECTED" in m for m in sess.messages))
            self.assertTrue(any("PARTIAL OR UNCERTAIN FILL" in m for m in sess.messages))
            self.assertTrue(any("PAPER TRADE ENTRY CONFIRMED" in m for m in sess.messages))
            self.assertTrue(any("PAPER TRADE EXIT CONFIRMED" in m for m in sess.messages))

            # Connectivity transitions: initial -> lost (once) -> persistent (no repeat) -> restored.
            ok_conn = {"fyers": {"connected": True, "status": "connected"}, "megabull": {"connected": True, "status": "connected"}}
            bad_conn = {"fyers": {"connected": False, "status": "token_expired", "token_expired": True, "error": "expired"}, "megabull": {"connected": True, "status": "connected"}}
            svc.observe_connectivity(ok_conn)
            svc.observe_connectivity(bad_conn)
            svc.observe_connectivity(bad_conn)
            svc.observe_connectivity(ok_conn)
            svc.flush_once()
            alerts = [m for m in sess.messages if "[CONNECTION / AUTH ALERT: FYERS]" in m]
            restored = [m for m in sess.messages if "[CONNECTION RESTORED: FYERS]" in m]
            self.assertEqual(len(alerts), 1)
            self.assertEqual(len(restored), 1)

    def test_api_retries_rate_limit_and_trading_isolation(self):
        sess = FakeTelegramSession()
        # Inject 429 rate-limit + network timeout, then success.
        sess.fail_sequence = [
            FakeResponse(429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 0.01}}),
            requests.Timeout("timed out"),
        ]
        client = TelegramBotClient(SECRET_TOKEN, session=sess)
        with patch("time.sleep"):
            client.send_message(222, "retry check")
        self.assertEqual(sess.messages, ["retry check"])

        # Token redaction on error.
        sess.fail_sequence = [FakeResponse(400, {"ok": False, "error_code": 400, "description": f"bad url {SECRET_TOKEN}"})]
        with self.assertRaises(TelegramClientError) as ctx:
            client.send_message(222, "fail")
        self.assertNotIn(SECRET_TOKEN, str(ctx.exception))

        # Continued trading operation when Telegram fails permanently.
        with tempfile.TemporaryDirectory() as tmp:
            import os
            rt, mgr, state, svc, sess2 = self._build_env(Path(tmp))
            sess2.fail_sequence = [requests.ConnectionError("offline")] * 5
            with patch.dict(os.environ, {"PGDATABASE": ""}):
                svc.notify_startup()
            with patch("time.sleep"):
                sent = svc.flush_once()
            self.assertEqual(sent, 0)
            self.assertGreaterEqual(len(svc.errors), 1)
            # Overview remains clean and never exposes token.
            ov_text = json.dumps(state.overview())
            self.assertNotIn(SECRET_TOKEN, ov_text)

    def test_eod_reports_zero_trade_provisional_corrected_and_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, mgr, state, svc, sess = self._build_env(Path(tmp))

            # 1. Zero-trade session with incomplete reconciliation -> PROVISIONAL + attachments.
            prov = build_eod_report(
                session_date="2026-03-09", mode="shadow", trades=[], decision_log=[],
                reconciliation={"reconciled": False, "reason": "untracked_order", "open_orders": 1, "open_positions": 0},
                backup_info=None,
            )
            self.assertEqual(prov["report_status"], "PROVISIONAL_RECONCILIATION_INCOMPLETE")
            self.assertIsNone(prov["trading_performance"]["win_rate"])
            self.assertIsNone(prov["trading_performance"]["profit_factor"])
            svc.notify_eod_report(prov, decision_log=[])
            svc.flush_once()
            self.assertTrue(any("PROVISIONAL EOD REPORT" in m for m in sess.messages))
            self.assertEqual(len(sess.documents), 2)

            # 2. Subsequent reconciled final report -> CORRECTED FINAL + JSON/CSV valid.
            trades = [{
                "intent_id": "11111111-1111-1111-1111-111111111111",
                "strategy_id": "mtf_momentum_v1", "strategy_version": "1.0.0",
                "underlying": "NIFTY", "option_symbol": "NSE:NIFTY2631024100CE", "side": "CE",
                "units": 65, "opened_at_utc": "2026-03-09T05:00:00+00:00",
                "closed_at_utc": "2026-03-09T05:15:00+00:00",
                "entry_price": "45.00", "exit_price": "60.00", "stop_price": "39.00", "target_price": "60.00",
                "exit_reason": "target", "gross_pnl_inr": "975.00", "costs_inr": "125.00",
                "net_pnl_inr": "850.00", "planned_loss_inr": "450.00", "regime": "trending_up",
            }]
            final_rep = build_eod_report(
                session_date="2026-03-09", mode="paper", trades=trades, decision_log=[],
                reconciliation={"reconciled": True, "open_orders": 0, "open_positions": 0},
                backup_info={"backup_sha256": "a" * 64},
                cumulative_realized_pnl=Decimal("850.00"),
            )
            self.assertEqual(final_rep["report_status"], "FINAL_RECONCILED")
            svc.notify_eod_report(final_rep, decision_log=[])
            svc.flush_once()
            self.assertTrue(any("CORRECTED FINAL EOD REPORT" in m for m in sess.messages))

            json_bytes = export_eod_evidence_json(final_rep, decision_log=[])
            parsed = json.loads(json_bytes)
            self.assertEqual(parsed["report"]["financial_performance"]["net_realized_pnl_inr"], "850.00")
            self.assertNotIn(SECRET_TOKEN, json_bytes.decode())

            csv_bytes = export_eod_trades_csv(trades)
            rows = list(csv.DictReader(io.StringIO(csv_bytes.decode())))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["net_pnl_inr"], "850.00")

            # 3. Missing timestamps / planned_loss handled safely without fabricating metrics.
            partial_rep = build_eod_report(
                session_date="2026-03-09", mode="paper",
                trades=[{"strategy_id": "s1", "net_pnl_inr": "10.00"}],
                decision_log=[], reconciliation=None, backup_info=None,
            )
            self.assertEqual(partial_rep["trading_performance"]["avg_holding_duration"], "unavailable")
            self.assertIsNone(partial_rep["trading_performance"]["realized_avg_r_multiple"])
            self.assertEqual(partial_rep["report_status"], "PROVISIONAL_RECONCILIATION_INCOMPLETE")

    def test_expired_confirmation_and_background_worker_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, mgr, state, svc, sess = self._build_env(Path(tmp))
            prompt = svc.handle_update(_make_update(50, "/pause"))
            code = prompt.split("/confirm ")[1].split()[0]
            # Confirm after confirmation TTL expires -> rejected.
            future = datetime.now(timezone.utc) + timedelta(seconds=120)
            expired_reply = svc.handle_update(_make_update(51, f"/confirm {code}", msg_date=int(future.timestamp())), now=future)
            self.assertIn("expired", expired_reply.lower())
            self.assertFalse(rt.state.paused)

            # Background thread start -> enqueue -> graceful stop drains cleanly.
            self.assertTrue(svc.start(send_startup=False))
            svc._enqueue(text="[CONNECTIVITY TEST] background worker check", critical=True)
            svc.stop(timeout=2.0)
            self.assertTrue(any("[CONNECTIVITY TEST]" in m for m in sess.messages))

    def test_html_styling_escaping_and_plain_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt, mgr, state, svc, sess = self._build_env(Path(tmp))

            # Escaping special HTML chars inside dynamic error/rationale fields.
            svc.observe_connectivity({
                "fyers": {"connected": True, "status": "connected"},
                "megabull": {"connected": True, "status": "connected"},
            })
            svc.observe_connectivity({
                "fyers": {"connected": False, "status": "error", "error": "rate <limit> & timeout"},
                "megabull": {"connected": True, "status": "connected"},
            })
            svc.flush_once()
            send_calls = [c for m, c in sess.calls if m == "sendMessage"]
            self.assertEqual(send_calls[-1]["json"]["parse_mode"], "HTML")
            self.assertIn("<b>", send_calls[-1]["json"]["text"])
            self.assertIn("rate &lt;limit&gt; &amp; timeout", send_calls[-1]["json"]["text"])

            # HTTP 400 parse_entities error triggers safe plain-text fallback without failing.
            sess.fail_sequence = [
                FakeResponse(400, {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}),
            ]
            client = TelegramBotClient(SECRET_TOKEN, session=sess)
            res = client.send_message(999, "🚀 <b>Hello</b> <code>NIFTY &amp; BANKNIFTY</code>")
            self.assertEqual(len(res), 1)
            fallback_payload = sess.calls[-1][1]["json"]
            self.assertNotIn("parse_mode", fallback_payload)
            self.assertEqual(fallback_payload["text"], "🚀 Hello NIFTY & BANKNIFTY")


if __name__ == "__main__":
    unittest.main()

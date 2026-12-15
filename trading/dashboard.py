"""Local browser dashboard HTTP server and JSON API covering all 9 required sections."""

from __future__ import annotations

import json
import os
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .archive import coverage
from .backup import disk_health
from .config import PROJECT_ROOT, load_project_env
from .discovery import discover_candidates
from .execution import MegaBullClient, MegaBullExecutionError, PaperExecutionManager
from .history import IST, SYMBOLS
from .operations import operational_summary
from .indicators import parse_bars
from .live_data import FyersLiveClient, check_connectivity
from .policy import APPROVED_POLICY
from .replay import replay_index_prices
from .runtime import TradingRuntime, session_owner
from .schedule import DEFAULT_SQUARE_OFF, market_phase, session_schedule
from .session_evidence import load_observations, session_coverage
from .telegram import TelegramConfig, TelegramService


STATIC_HTML = Path(__file__).with_name("static") / "index.html"


class DashboardState:
    """Thread-safe container linking TradingRuntime, archive data, and research snapshots."""

    def __init__(
        self,
        runtime: TradingRuntime,
        *,
        archive_root: Path = Path("var/history"),
        connectivity_ttl_seconds: int = 45,
        auto_clients: bool = False,
    ):
        self.runtime = runtime
        self.archive_root = archive_root
        self.lock = runtime.lock
        self.last_discovery: dict | None = None
        self.last_qualifications = runtime.qualification_reports
        self.connectivity_ttl_seconds = connectivity_ttl_seconds
        self.auto_clients = auto_clients
        self.last_connectivity: dict | None = None
        self.telegram: TelegramService | None = None
        self._coverage_lock = threading.Lock()
        self._coverage_checked = float("-inf")
        self._coverage = []

    def _load_archived_bars(self) -> tuple[list, list]:
        audit = coverage(self.archive_root)
        complete_days = sorted({
            s["day_ist"]
            for s in audit["sessions"]
            if s["minute_check"]["status"] == "complete"
        })
        n_bars, b_bars = [], []
        from datetime import date, time
        for d_str in complete_days:
            day = date.fromisoformat(d_str)
            cutoff = datetime.combine(day, time(15, 30), IST)
            try:
                rep = replay_index_prices(self.archive_root, day, cutoff, 1)
                n_bars.extend(parse_bars(rep["events"], SYMBOLS["NIFTY"]))
                b_bars.extend(parse_bars(rep["events"], SYMBOLS["BANKNIFTY"]))
            except Exception:
                continue
        return n_bars, b_bars

    def run_offline_research(self, *, allow_bsm_proxy: bool = True) -> dict:
        quals = self.runtime.qualify(self.runtime.strategies)
        n_bars, b_bars = self._load_archived_bars()
        disc = discover_candidates(n_bars, b_bars, allow_bsm_proxy=allow_bsm_proxy) if n_bars and b_bars else {}
        with self.lock:
            self.last_discovery = {k: v for k, v in disc.items() if k != "runs"}
        return {"status": "OK" if any(q["stage_a_eligible"] for q in quals.values()) else "NO ELIGIBLE STRATEGIES",
                "discovery": self.last_discovery, "qualifications": quals}

    def _connectivity_clients(self) -> tuple[FyersLiveClient | None, Any]:
        fyers = self.runtime.fyers
        mb = self.runtime.exec_mgr.client if self.runtime.exec_mgr else None
        if self.auto_clients:
            if fyers is None:
                fyers = FyersLiveClient(snapshot_dir=self.runtime.var_root / "live")
                self.runtime.fyers = fyers
        return fyers, mb

    def refresh_connectivity(self, *, reload_env: bool = True) -> dict:
        if reload_env and self.auto_clients:
            load_project_env(reload_if_changed=True)
        fyers, mb = self._connectivity_clients()
        changed = fyers.refresh_credentials() if fyers else False
        conn = check_connectivity(fyers, mb)
        with self.lock:
            if self.last_connectivity and self.last_connectivity["checked_utc"] > conn["checked_utc"]:
                return self.last_connectivity
            if changed or not conn.get("ready_for_" + self.runtime.state.mode):
                self.runtime.state.pre_market_passed = False
            self.last_connectivity = conn
            events = self.runtime.record_connectivity(conn)
        if self.telegram is not None:
            try:
                self.telegram.observe_connectivity(conn, events)
            except Exception:
                pass
        return conn

    def _current_connectivity(self) -> dict:
        with self.lock:
            cached = self.last_connectivity
        if cached is not None:
            return cached
        return self.refresh_connectivity(reload_env=False)

    def overview(self) -> dict:
        conn = self._current_connectivity()
        now = datetime.now(timezone.utc)
        mkt = market_phase(now)
        with self.lock:
            rt = self.runtime.state.to_dict()
            heartbeat = rt["last_heartbeat_utc"]
            age = (now - datetime.fromisoformat(heartbeat)).total_seconds() if heartbeat else None
            fresh = age is not None and 0 <= age <= 120
            session_active = (fresh and rt["mode"] != "offline" and rt["active_session"] == mkt["session"]
                              and rt["last_phase"] == mkt["phase"]
                              and mkt["phase"] in ("open", "late_session", "square_off_window"))
            mgr = self.runtime.exec_mgr
            ready = bool(session_active and rt["mode"] == "paper" and mkt["entries_window_open"]
                         and rt["pre_market_passed"] and conn["ready_for_paper"]
                         and not any(rt[k] for k in ("paused", "emergency_stop", "crash_uncertain",
                                                    "consecutive_data_failures"))
                         and self.runtime.qualified_strategy_ids and mgr and not mgr.uncertain
                         and not mgr.intervention_required and not mgr.daily_stop and not mgr.active_position
                         and mgr.completed_today < APPROVED_POLICY.max_completed_trades_per_day
                         and self.runtime.last_poll_minute == now.replace(second=0, microsecond=0)
                         and any(c.get("instrument_token") for chain in self.runtime.latest_option_chains.values()
                                 for c in chain["contracts"]))
            return {
                "application": "Trading-Algorithm Autonomous Options System",
                "mode": rt["mode"],
                "session_active": session_active,
                "heartbeat_fresh": fresh,
                "heartbeat_age_seconds": int(age) if age is not None else None,
                "pre_market_passed": rt["pre_market_passed"],
                "pre_market_blockers": rt["pre_market_blockers"],
                "paper_ready": ready,
                "qualified_strategy_ids": sorted(self.runtime.qualified_strategy_ids),
                "paused": rt["paused"],
                "emergency_stop": rt["emergency_stop"],
                "crash_uncertain": rt["crash_uncertain"],
                "last_phase": rt["last_phase"],
                "last_heartbeat_utc": rt["last_heartbeat_utc"],
                "market_status": mkt,
                "connectivity": conn,
                "telegram": self.telegram.config.safe_summary() if self.telegram else TelegramConfig.from_env().safe_summary(),
                "policy": asdict(APPROVED_POLICY),
                "warnings": rt["errors"],
            }

    def intelligence(self) -> dict:
        with self.lock:
            return self.runtime.latest_intel or {"status": "INSUFFICIENT DATA", "reason": "no_market_ticks_yet"}

    def strategies(self) -> dict:
        with self.lock:
            items = [
                {
                    "strategy_id": s.strategy_id,
                    "version": s.version,
                    "description": s.description,
                    "parameters": s.parameters,
                    "qualification": self.last_qualifications.get(s.strategy_id),
                }
                for s in self.runtime.strategies
            ]
            return {"strategies": items}

    def paper_trading(self) -> dict:
        with self.lock:
            mgr = self.runtime.exec_mgr
            if mgr is None:
                return {"configured": False, "active_position": None, "completed_trades": [], "submitted_intents": {}}
            pos = mgr.active_position
            return {
                "configured": True,
                "active_position": {
                    "option_symbol": pos.option_symbol,
                    "side": pos.side,
                    "units": pos.units,
                    "entry_price": str(pos.entry_price),
                    "stop_price": str(pos.stop_price),
                    "target_price": str(pos.target_price),
                    "status": pos.status,
                } if pos else None,
                "completed_trades": mgr.completed_trades[-50:],
                "submitted_intents": list(mgr.submitted_intents.values())[-50:],
            }

    def portfolio(self) -> dict:
        with self.lock:
            mgr = self.runtime.exec_mgr
            base = float(APPROVED_POLICY.starting_capital_inr)
            realized = float(mgr.total_realized_pnl) if mgr else 0.0
            equity = base + realized
            return {
                "starting_capital_inr": APPROVED_POLICY.starting_capital_inr,
                "current_equity_inr": round(equity, 2),
                "realized_pnl_today_inr": str(mgr.realized_pnl_today) if mgr else "0.00",
                "total_realized_pnl_inr": str(mgr.total_realized_pnl) if mgr else "0.00",
                "drawdown_from_baseline_inr": round(max(0.0, base - equity), 2),
                "max_drawdown_limit_inr": APPROVED_POLICY.baseline_drawdown_limit_inr,
                "daily_loss_limit_inr": APPROVED_POLICY.daily_loss_limit_inr,
                "completed_today": mgr.completed_today if mgr else 0,
                "max_trades_per_day": APPROVED_POLICY.max_completed_trades_per_day,
                "daily_stop": mgr.daily_stop if mgr else False,
                "intervention_required": mgr.intervention_required if mgr else False,
                "uncertain": mgr.uncertain if mgr else self.runtime.state.crash_uncertain,
            }

    def research(self) -> dict:
        with self._coverage_lock:
            if time.monotonic() - self._coverage_checked >= 60:
                self._coverage = load_observations(self.runtime.var_root / "live")[-1]["sessions"]
                today = datetime.now(IST).date()
                if not any(r["session"] == today.isoformat() for r in self._coverage):
                    detail = session_coverage(today, {})
                    if detail["expected_minutes"]:
                        self._coverage.append(detail)
                self._coverage_checked = time.monotonic()
        with self.lock:
            return {
                "evidence_coverage": self._coverage,
                "latest_hypothetical_research": (self.runtime.state.decision_log[-1].get("research")
                                                 if self.runtime.state.decision_log else None),
                "discovery": self.last_discovery,
                "qualifications": self.last_qualifications,
            }

    def data_centre(self) -> dict:
        audit = coverage(self.archive_root)
        disk = disk_health(self.runtime.var_root)
        conn = self._current_connectivity()
        return {
            "disk": disk,
            "connectivity": conn,
            "archive_issues": audit["archive_issues"],
            "sessions_count": len(audit["sessions"]),
            "sessions": audit["sessions"][-20:],
        }

    def audit_logs(self) -> dict:
        with self.lock:
            now = datetime.now(IST)
            return {
                "provider_operations": operational_summary(self.runtime.state.operational_events, now.date().isoformat(), now),
                "decisions": list(reversed(self.runtime.state.decision_log[-100:])),
                "daily_reports": self.runtime.state.daily_reports,
                "errors": list(reversed(self.runtime.state.errors[-50:])),
            }

    def handle_control(self, action: str, payload: dict) -> dict:
        with self.lock:
            if action == "pause":
                self.runtime.pause()
            elif action == "resume":
                self.runtime.resume()
            elif action == "emergency_stop":
                return self.runtime.emergency_shutdown()
            elif action == "clear_intervention":
                return self.runtime.clear_crash_and_intervention(operator_note=payload.get("note", "dashboard_reset"))
            elif action == "set_mode":
                mode = payload.get("mode")
                if mode not in ("offline", "shadow", "paper"):
                    raise ValueError("Unsupported operating mode")
                if self.runtime.exec_mgr and self.runtime.exec_mgr.active_position:
                    raise ValueError("Cannot change mode while a position or order is active")
                self.runtime.invalidate_preflight()
                if self.runtime.state.mode != mode:
                    self.runtime.state.mode = mode
                    self.runtime.record_mode_change()
                self.runtime.save_state()
            elif action == "run_research":
                pass
            elif action == "refresh_connectivity":
                self.runtime.invalidate_preflight()
            else:
                raise ValueError(f"Unknown control action: {action}")
        if action == "run_research":
            return self.run_offline_research(allow_bsm_proxy=bool(payload.get("allow_bsm_proxy", True)))
        if action == "refresh_connectivity":
            return {"ok": True, "connectivity": self.refresh_connectivity(reload_env=True)}
        return {"ok": True, "state": self.runtime.state.to_dict()}


def create_server(
    dashboard_state: DashboardState,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Create the local browser dashboard HTTP server (bound to localhost)."""

    if host not in ("localhost", "127.0.0.1"):
        raise ValueError("Trading controls require a loopback dashboard")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, data: dict) -> None:
            body = json.dumps(data, indent=2, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            routes = {
                "/api/overview": dashboard_state.overview,
                "/api/intelligence": dashboard_state.intelligence,
                "/api/strategies": dashboard_state.strategies,
                "/api/paper-trading": dashboard_state.paper_trading,
                "/api/portfolio": dashboard_state.portfolio,
                "/api/research": dashboard_state.research,
                "/api/data-centre": dashboard_state.data_centre,
                "/api/audit": dashboard_state.audit_logs,
            }
            if path == "/" or path == "/index.html":
                html = STATIC_HTML.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if path in routes:
                try:
                    self._send_json(HTTPStatus.OK, routes[path]())
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc) if isinstance(exc, ValueError) else "Request failed"})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if (self.headers.get_content_type() != "application/json"
                    or self.headers.get("Origin", "http://" + self.headers["Host"]) != "http://" + self.headers["Host"]
                    or self.headers["Host"].split(":")[0] not in ("localhost", "127.0.0.1")):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "local JSON controls only"})
                return
            if path != "/api/controls":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(min(length, 65536)) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
                action = str(payload.get("action", ""))
                res = dashboard_state.handle_control(action, payload)
                self._send_json(HTTPStatus.OK, res)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) if isinstance(exc, ValueError) else "Request failed"})

    return ThreadingHTTPServer((host, port), Handler)


def serve_dashboard(*, var_root: Path = PROJECT_ROOT / "var", **kwargs):
    with session_owner(var_root):
        return _serve_dashboard(var_root=var_root, **kwargs)


def _serve_dashboard(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    archive_root: Path = Path("var/history"),
    var_root: Path = Path("var"),
    connectivity_interval_seconds: int = 45,
    mode: str = "shadow",
    ticks: int | None = None,
    interval_seconds: int = 60,
) -> dict:
    if ticks is not None and ticks < 1 or not 1 <= interval_seconds <= 60:
        raise ValueError("Use a positive tick limit and a 1-60 second interval")
    load_project_env(reload_if_changed=True)
    fyers_client = FyersLiveClient(snapshot_dir=var_root / "live")
    exec_mgr = None
    if os.environ.get("MEGABULL_API_KEY", "").strip():
        try:
            exec_mgr = PaperExecutionManager(MegaBullClient())
        except MegaBullExecutionError:
            exec_mgr = None
    rt = TradingRuntime(
        mode=mode,
        fyers_client=fyers_client,
        execution_manager=exec_mgr,
        var_root=var_root,
    )
    rt.detect_uncertain_restart()
    rt.load_qualifications()
    state = DashboardState(
        rt,
        archive_root=archive_root,
        connectivity_ttl_seconds=connectivity_interval_seconds,
        auto_clients=True,
    )
    server = create_server(state, host=host, port=port)

    tg = TelegramService(state)
    state.telegram = tg
    rt.on_tick_event = tg.notify_tick_events
    rt.on_risk_event = tg.observe_risk_state
    rt.on_eod_report = lambda report: tg.notify_eod_report(report, decision_log=list(rt.state.decision_log),
                                                          operational_events=report["provider_operations"]["events"])
    if exec_mgr is not None:
        exec_mgr.on_trade_event = tg.notify_trade_event
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"Dashboard and {mode} session running at {url}", flush=True)
    http = threading.Thread(target=server.serve_forever, name="local-dashboard", daemon=True)
    http.start()
    count = 0
    next_check = 0
    last = None
    health_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="provider-health")
    assessment_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stage-a-assessment")
    assessment = None
    assessed_checkpoint = None
    next_assessment = 0
    retried_minute = None
    health_check = None

    def refresh_health():
        try:
            state.refresh_connectivity()
        except Exception:
            with rt.lock:
                rt.state.pre_market_passed = False
                rt.state.errors.append("Provider health check interrupted. Re-check connectivity.")

    try:
        if open_browser:
            webbrowser.open(url)
        if tg.start(send_startup=False):
            health_check = health_worker.submit(tg.notify_startup)
        while ticks is None or count < ticks:
            try:
                last = rt.advance_session()
                if rt.use_db:
                    sampled = rt.last_poll_minute.astimezone(IST) if rt.last_poll_minute else None
                    at_square_off = (sampled is not None and sampled.date().isoformat() == rt.state.active_session
                                     and sampled.time() >= DEFAULT_SQUARE_OFF)
                    checkpoint = (rt.state.active_session, at_square_off or rt.state.post_market_done)
                    if assessment is not None and assessment.done():
                        try:
                            assessment.result()
                        except Exception:
                            assessed_checkpoint = None
                            next_assessment = time.monotonic() + 300
                            rt.state.errors.append("Automatic Stage A assessment failed. Inspect the registry and evidence access.")
                        assessment = None
                    if assessment is None and checkpoint != assessed_checkpoint and time.monotonic() >= next_assessment:
                        assessment = assessment_worker.submit(rt.qualify, rt.strategies, changed_only=True)
                        assessed_checkpoint = checkpoint
                tg.observe_market_phase()
                tg.observe_risk_state(rt.state.to_dict(), rt.exec_mgr)
                if time.monotonic() >= next_check and (health_check is None or health_check.done()):
                    health_check = health_worker.submit(refresh_health)
                    idle = rt.state.last_phase in ("non_trading_day", "before_open", "closed", "post_market")
                    next_check = time.monotonic() + max(300 if idle else 10, connectivity_interval_seconds)
            except Exception as exc:
                rt.state.pre_market_passed = False
                rt.state.errors.append(f"Session cycle failed ({type(exc).__name__}). Entries blocked.")
            count += 1
            if ticks is None or count < ticks:
                # Keep minute polling aligned despite network latency and long-running sessions.
                delay = interval_seconds - ((time.time() - 3) % interval_seconds)
                current_minute = datetime.now(timezone.utc).replace(second=0, microsecond=0)
                schedule = session_schedule(current_minute.astimezone(IST).date())
                if (rt.state.mode != "offline" and schedule.is_trading_day
                        and schedule.open_dt() + timedelta(minutes=1) <= current_minute < schedule.close_dt()
                        and current_minute != rt.last_poll_minute and current_minute != retried_minute):
                    # One fresh attempt after a transient read failure or an overrun of the scheduled tick.
                    delay = min(delay, 5)
                    retried_minute = current_minute
                time.sleep(delay)
    except KeyboardInterrupt:
        pass
    finally:
        assessment_worker.shutdown(wait=True)
        health_worker.shutdown(wait=True)
        rt._paper_worker.shutdown(wait=True, cancel_futures=True)
        rt._master_worker.shutdown(wait=True, cancel_futures=True)
        server.shutdown()
        http.join()
        server.server_close()
        tg.stop()
    return {"cycles": count, "last_result": last, "state": rt.state.to_dict()}

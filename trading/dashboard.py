"""Local browser dashboard HTTP server and JSON API covering all 9 required sections."""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from dataclasses import asdict
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .archive import coverage
from .backup import disk_health
from .config import load_project_env
from .discovery import discover_candidates
from .execution import MegaBullClient, MegaBullExecutionError, PaperExecutionManager
from .history import SYMBOLS
from .indicators import parse_bars
from .live_data import FyersLiveClient, check_connectivity
from .policy import APPROVED_POLICY
from .replay import replay_index_prices
from .runtime import TradingRuntime
from .schedule import market_phase
from .strategies import default_strategies
from .telegram import TelegramConfig, TelegramService
from .validation import qualify_strategy_stage_a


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
        self.lock = threading.Lock()
        self.last_discovery: dict | None = None
        self.last_qualifications: dict[str, dict] = {}
        self.connectivity_ttl_seconds = connectivity_ttl_seconds
        self.auto_clients = auto_clients
        self._injected_fyers_sdk = bool(runtime.fyers is not None and runtime.fyers._sdk is not None)
        self.last_connectivity: dict | None = None
        self.telegram: TelegramService | None = None

    def _load_archived_bars(self) -> tuple[list, list]:
        audit = coverage(self.archive_root)
        complete_days = sorted({
            s["day_ist"]
            for s in audit["sessions"]
            if s["minute_check"]["status"] == "complete"
        })
        n_bars, b_bars = [], []
        from datetime import date, time
        from .history import IST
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
        n_bars, b_bars = self._load_archived_bars()
        if not n_bars or not b_bars:
            return {"status": "INSUFFICIENT DATA", "reason": "no_complete_archived_sessions"}
        disc = discover_candidates(n_bars, b_bars, allow_bsm_proxy=allow_bsm_proxy)
        quals = {}
        for strat in default_strategies():
            quals[strat.strategy_id] = qualify_strategy_stage_a(
                strat,
                n_bars,
                b_bars,
                allow_bsm_proxy=allow_bsm_proxy,
                trials_tested=disc["candidate_count"],
            )
        with self.lock:
            self.last_discovery = {k: v for k, v in disc.items() if k != "runs"}
            self.last_qualifications = quals
        return {"status": "OK", "discovery": self.last_discovery, "qualifications": quals}

    def _connectivity_clients(self) -> tuple[FyersLiveClient | None, Any]:
        fyers = self.runtime.fyers
        mb = self.runtime.exec_mgr.client if self.runtime.exec_mgr else None
        if self.auto_clients:
            if not self._injected_fyers_sdk:
                fyers = FyersLiveClient(snapshot_dir=self.runtime.var_root / "live")
                self.runtime.fyers = fyers
            if mb is None and os.environ.get("MEGABULL_API_KEY", "").strip():
                try:
                    mb = MegaBullClient()
                except MegaBullExecutionError:
                    mb = None
        return fyers, mb

    def refresh_connectivity(self, *, reload_env: bool = True) -> dict:
        if reload_env and self.auto_clients:
            load_project_env(reload_if_changed=True)
        fyers, mb = self._connectivity_clients()
        conn = check_connectivity(fyers, mb)
        with self.lock:
            self.last_connectivity = conn
        if self.telegram is not None:
            try:
                self.telegram.observe_connectivity(conn)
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
            session_active = (
                not rt["paused"]
                and not rt["emergency_stop"]
                and not rt["crash_uncertain"]
                and rt["last_phase"] in ("open", "late_session")
            )
            return {
                "application": "Trading-Algorithm Autonomous Options System",
                "mode": rt["mode"],
                "session_active": session_active,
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
        with self.lock:
            return {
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
            return {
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
                self.runtime.state.mode = mode
                self.runtime.save_state()
            elif action == "run_research":
                pass
            elif action == "refresh_connectivity":
                pass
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
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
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
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def serve_dashboard(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    archive_root: Path = Path("var/history"),
    var_root: Path = Path("var"),
    connectivity_interval_seconds: int = 45,
) -> None:
    load_project_env(reload_if_changed=True)
    fyers_client = FyersLiveClient(snapshot_dir=var_root / "live")
    exec_mgr = None
    if os.environ.get("MEGABULL_API_KEY", "").strip():
        try:
            exec_mgr = PaperExecutionManager(MegaBullClient())
        except MegaBullExecutionError:
            exec_mgr = None
    rt = TradingRuntime(
        mode="shadow",
        fyers_client=fyers_client,
        execution_manager=exec_mgr,
        var_root=var_root,
    )
    rt.detect_uncertain_restart()
    state = DashboardState(
        rt,
        archive_root=archive_root,
        connectivity_ttl_seconds=connectivity_interval_seconds,
        auto_clients=True,
    )
    # Run an immediate verified startup connectivity check before serving.
    state.refresh_connectivity(reload_env=False)

    tg = TelegramService(state)
    state.telegram = tg
    rt.on_tick_event = tg.notify_tick_events
    rt.on_risk_event = tg.observe_risk_state
    rt.on_eod_report = tg.notify_eod_report
    if exec_mgr is not None:
        exec_mgr.on_trade_event = tg.notify_trade_event
    tg.start(send_startup=True)

    stop_event = threading.Event()

    def _periodic_connectivity() -> None:
        while not stop_event.wait(max(10, connectivity_interval_seconds)):
            try:
                state.refresh_connectivity(reload_env=True)
                tg.observe_market_phase()
                tg.observe_risk_state(rt.state.to_dict(), rt.exec_mgr)
            except Exception:
                continue

    monitor = threading.Thread(target=_periodic_connectivity, daemon=True)
    monitor.start()

    server = create_server(state, host=host, port=port)
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"Dashboard running at {url}")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        tg.stop()
        server.server_close()

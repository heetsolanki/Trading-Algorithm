"""Unified Autonomous Market-Session Controller (Shadow & Controlled Paper Modes)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .archive import json_digest
from .backup import backup_full_system, disk_health
from .execution import MegaBullClient, PaperExecutionManager
from .history import IST, SYMBOLS
from .indicators import Bar, build_market_intelligence
from .live_data import FyersLiveClient, LiveDataError, check_connectivity
from .opportunity import score_opportunities
from .options_analytics import analyze_option_chain
from .policy import APPROVED_POLICY
from .reporting import build_eod_report
from .schedule import market_phase
from .strategies import Strategy, default_strategies


VALID_MODES = ("offline", "shadow", "paper")


@dataclass
class RuntimeState:
    mode: str = "shadow"
    paused: bool = False
    emergency_stop: bool = False
    crash_uncertain: bool = False
    last_phase: str = "idle"
    last_heartbeat_utc: str | None = None
    active_session: str | None = None
    pre_market_passed: bool = False
    post_market_done: bool = False
    consecutive_data_failures: int = 0
    decision_log: list[dict] = field(default_factory=list)
    daily_reports: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    operational_events: list[dict] = field(default_factory=list)
    connection_failures: int = 0
    execution_failures: int = 0
    risk_interventions: int = 0

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "paused": self.paused,
            "emergency_stop": self.emergency_stop,
            "crash_uncertain": self.crash_uncertain,
            "last_phase": self.last_phase,
            "last_heartbeat_utc": self.last_heartbeat_utc,
            "active_session": self.active_session,
            "pre_market_passed": self.pre_market_passed,
            "post_market_done": self.post_market_done,
            "consecutive_data_failures": self.consecutive_data_failures,
            "decisions_recorded": len(self.decision_log),
            "errors": self.errors[-20:],
        }


class TradingRuntime:
    """Orchestrates pre-market, market-hours, post-market, and crash-recovery operations."""

    def __init__(
        self,
        *,
        mode: str = "shadow",
        strategies: Sequence[Strategy] | None = None,
        fyers_client: FyersLiveClient | None = None,
        execution_manager: PaperExecutionManager | None = None,
        var_root: Path = Path("var"),
        use_db: bool | None = None,
    ):
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid runtime mode: {mode}")
        self.state = RuntimeState(mode=mode)
        self.strategies: list[Strategy] = list(strategies) if strategies is not None else default_strategies()
        # Paper entries require explicit Stage A / Stage B qualification with observed option evidence.
        self.qualified_strategy_ids: set[str] = set()
        self.qualification_reports: dict[str, dict] = {}
        self.fyers = fyers_client
        self.exec_mgr = execution_manager
        self.var_root = var_root
        self.use_db = bool(os.environ.get("PGDATABASE")) if use_db is None else use_db
        self.nifty_bars: list[Bar] = []
        self.banknifty_bars: list[Bar] = []
        self.latest_intel: dict | None = None
        self.latest_option_chains: dict[str, dict] = {}
        self.state_file = var_root / "runtime_state.json"
        self.on_tick_event = None
        self.on_eod_report = None
        self.on_risk_event = None

    def register_qualified_strategy(self, qualification_report: dict) -> None:
        """Promote a strategy for paper mode ONLY if it passed genuine Stage A checks."""
        if not qualification_report.get("stage_a_eligible"):
            raise ValueError("Cannot authorize strategy for paper mode: stage_a_eligible is False")
        if qualification_report.get("data_fidelity") == "DISCLOSED_BSM_ESTIMATE_NOT_OBSERVED":
            raise ValueError("Estimated BSM proxy data cannot qualify a strategy for paper execution")
        if not qualification_report.get("checks", {}).get("observed_option_data"):
            raise ValueError("Observed option market data is required for Stage A paper eligibility")
        sid = str(qualification_report["strategy_id"])
        self.qualified_strategy_ids.add(sid)
        self.qualification_reports[sid] = qualification_report
        self._persist_strategy_qualification(qualification_report)

    def _persist_strategy_qualification(self, report: dict) -> None:
        if not self.use_db:
            return
        try:
            from psycopg.types.json import Jsonb
            from .catalog import _schema, database

            with database() as conn:
                _schema(conn, install=True, autonomous=True)
                conn.execute(
                    """INSERT INTO trading_audit.strategy_registry
                       (strategy_id, strategy_version, lifecycle_state, parameters, qualification_sha256, qualification_report)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (strategy_id, strategy_version) DO UPDATE SET
                         lifecycle_state = EXCLUDED.lifecycle_state,
                         qualification_sha256 = EXCLUDED.qualification_sha256,
                         qualification_report = EXCLUDED.qualification_report,
                         updated_at = clock_timestamp()""",
                    (
                        report["strategy_id"],
                        report["strategy_version"],
                        report.get("lifecycle_state", "paper_entry_eligible"),
                        Jsonb(report.get("parameters", {})),
                        report.get("qualification_sha256"),
                        Jsonb(report),
                    ),
                )
        except Exception as exc:
            self.state.errors.append(f"Strategy DB sync skipped: {exc}")

    def _persist_tick_audit(self, audit_entry: dict) -> None:
        if not self.use_db:
            return
        try:
            from psycopg.types.json import Jsonb
            from .catalog import _schema, database

            with database() as conn:
                _schema(conn, install=True, autonomous=True)
                conn.execute(
                    """INSERT INTO trading_audit.decision_audit
                       (decision_sha256, as_of_utc, mode, decision, payload)
                       VALUES (%s, %s, %s, %s, %s) ON CONFLICT (decision_sha256) DO NOTHING""",
                    (
                        audit_entry["decision_sha256"],
                        datetime.fromisoformat(audit_entry["as_of_utc"]),
                        audit_entry["mode"],
                        audit_entry["decision"],
                        Jsonb(audit_entry),
                    ),
                )
                conn.execute(
                    """UPDATE trading_audit.runtime_control
                       SET operating_mode=%s, paused=%s, emergency_stop=%s, crash_uncertain=%s,
                           active_session=%s, last_phase=%s, last_heartbeat=%s, state=%s
                       WHERE singleton""",
                    (
                        self.state.mode,
                        self.state.paused,
                        self.state.emergency_stop,
                        self.state.crash_uncertain,
                        self.state.active_session,
                        self.state.last_phase,
                        datetime.fromisoformat(audit_entry["as_of_utc"]),
                        Jsonb(self.state.to_dict()),
                    ),
                )
        except Exception as exc:
            self.state.errors.append(f"Audit DB sync failed: {exc}")

    def save_state(self) -> None:
        self.var_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "state": self.state.to_dict(),
            "open_position": (
                self.exec_mgr.active_position.option_symbol if (self.exec_mgr and self.exec_mgr.active_position) else None
            ),
            "uncertain": self.exec_mgr.uncertain if self.exec_mgr else False,
            "saved_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def detect_uncertain_restart(self) -> bool:
        """Crash recovery: if prior run ended with an open position or uncertainty, lock entries."""
        if not self.state_file.is_file():
            return False
        try:
            prior = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            self.state.crash_uncertain = True
            return True
        if prior.get("open_position") or prior.get("uncertain"):
            self.state.crash_uncertain = True
            self.state.errors.append("Uncertain prior shutdown detected; reconcile and approve before resuming entries")
            return True
        return False

    def clear_crash_and_intervention(self, *, operator_note: str = "operator_verified") -> dict:
        if self.exec_mgr is not None:
            rec = self.exec_mgr.reconcile()
            if not rec["reconciled"]:
                raise ValueError("Cannot clear uncertainty while MegaBull reconciliation disagrees")
            self.exec_mgr.uncertain = False
            self.exec_mgr.intervention_required = False
        self.state.crash_uncertain = False
        self.state.emergency_stop = False
        self.state.paused = False
        self.state.errors.append(f"Intervention cleared: {operator_note}")
        self.save_state()
        return self.state.to_dict()

    def pause(self) -> None:
        self.state.paused = True
        self.save_state()

    def resume(self) -> None:
        if self.state.emergency_stop or self.state.crash_uncertain:
            raise ValueError("Cannot resume while emergency_stop or crash_uncertain is active")
        self.state.paused = False
        self.save_state()

    def emergency_shutdown(self, *, cancel_pending: bool = True) -> dict:
        self.state.emergency_stop = True
        self.state.paused = True
        actions: list[str] = ["entries_disabled"]
        if cancel_pending and self.exec_mgr is not None:
            try:
                orders = self.exec_mgr.client.get_orders().get("open", [])
                pending_ids = [int(o["id"]) for o in orders if "id" in o]
                if pending_ids:
                    self.exec_mgr.client.cancel_orders(pending_ids)
                    actions.append(f"cancelled_open_orders:{len(pending_ids)}")
            except Exception as exc:
                self.state.errors.append(f"Emergency cancel check failed: {exc}")
        self.save_state()
        if self.on_risk_event is not None:
            try:
                self.on_risk_event(self.state.to_dict(), self.exec_mgr)
            except Exception:
                pass
        return {"emergency_stop": True, "actions": actions}

    def run_pre_market(self, at: datetime | None = None) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        phase = market_phase(now)
        disk = disk_health(self.var_root)
        conn = check_connectivity(self.fyers, self.exec_mgr.client if self.exec_mgr else None)
        crash_flagged = self.detect_uncertain_restart()

        reconcile_info = None
        if self.state.mode == "paper" and self.exec_mgr is not None and conn["megabull"]["connected"]:
            reconcile_info = self.exec_mgr.reconcile(now)
            if not reconcile_info["reconciled"]:
                self.state.crash_uncertain = True

        conn_ready = (
            True
            if self.state.mode == "offline"
            else (conn["ready_for_shadow"] if self.state.mode == "shadow" else conn["ready_for_paper"])
        )
        ready = (
            phase["is_trading_day"]
            and disk["healthy"]
            and not self.state.crash_uncertain
            and not self.state.emergency_stop
            and conn_ready
        )
        self.state.active_session = phase["session"]
        self.state.pre_market_passed = ready
        self.state.post_market_done = False
        self.state.last_phase = "pre_market"
        self.state.last_heartbeat_utc = now.isoformat()
        self.save_state()
        return {
            "phase": "pre_market",
            "ready": ready,
            "schedule": phase,
            "disk": disk,
            "connectivity": conn,
            "crash_uncertain": crash_flagged or self.state.crash_uncertain,
            "reconciliation": reconcile_info,
            "strategy_count": len(self.strategies),
        }

    def step_market_tick(
        self,
        *,
        at: datetime,
        nifty_bar: Bar | None = None,
        banknifty_bar: Bar | None = None,
        option_chains: dict[str, dict] | None = None,
        option_quotes: dict[str, float] | None = None,
    ) -> dict:
        """Execute one prioritized market-session tick:
        1. Risk & open-position monitoring (highest priority)
        2. Market-data ingestion & validation
        3. Market intelligence & shock check
        4. Opportunity scoring & paper/shadow decision logging
        """
        now = at.astimezone(timezone.utc)
        self.state.last_heartbeat_utc = now.isoformat()
        phase = market_phase(now)
        self.state.last_phase = phase["phase"]

        # Priority 1: Open position risk management & mandatory EOD square-off.
        exit_action = None
        if self.exec_mgr is not None and self.exec_mgr.active_position is not None:
            sym = self.exec_mgr.active_position.option_symbol
            bid = (option_quotes or {}).get(sym)
            exit_action = self.exec_mgr.manage_open_position(bid, now)

        # Priority 2: Ingest validated market bars.
        if nifty_bar is not None:
            self.nifty_bars.append(nifty_bar)
        if banknifty_bar is not None:
            self.banknifty_bars.append(banknifty_bar)
        if option_chains is not None:
            self.latest_option_chains = option_chains

        # Priority 3: Build Market Intelligence.
        intel = build_market_intelligence(self.nifty_bars[-240:], self.banknifty_bars[-240:], now)
        self.latest_intel = intel

        # Priority 4: Score opportunities only if entries are allowed.
        portfolio_state = None
        if self.exec_mgr is not None:
            portfolio_state = {
                "uncertain": self.exec_mgr.uncertain or self.state.crash_uncertain,
                "daily_stop": self.exec_mgr.daily_stop,
                "intervention_required": self.exec_mgr.intervention_required,
                "latest_snapshot": {
                    "open_positions": 1 if self.exec_mgr.active_position is not None else 0,
                    "completed_today": self.exec_mgr.completed_today,
                },
            }

        block_reasons: list[str] = []
        if self.state.paused:
            block_reasons.append("runtime_paused")
        if self.state.emergency_stop:
            block_reasons.append("emergency_stop_active")
        if self.state.crash_uncertain:
            block_reasons.append("crash_uncertainty_requires_approval")
        if self.state.consecutive_data_failures >= 3:
            block_reasons.append("connectivity_or_data_unreliable")

        if self.state.mode == "paper":
            candidate_pool = [s for s in self.strategies if s.strategy_id in self.qualified_strategy_ids]
            if not candidate_pool:
                block_reasons.append("no_stage_a_eligible_strategies")
        else:
            candidate_pool = self.strategies

        eligible_strats = [] if block_reasons else candidate_pool
        opp = score_opportunities(
            as_of=now,
            intel=intel,
            strategies=eligible_strats,
            option_chains=self.latest_option_chains,
            portfolio_state=portfolio_state,
        )
        if block_reasons:
            opp["blockers"] = sorted(set(opp["blockers"] + block_reasons))
            opp["decision"] = "NO TRADE"
            opp["selected_opportunity"] = None

        exec_receipt = None
        if self.state.mode == "paper" and self.exec_mgr is not None and opp["decision"] == "TRADE CANDIDATE":
            exec_receipt = self.exec_mgr.submit_entry(opp, at=now)
        elif self.state.mode == "shadow" and opp["decision"] == "TRADE CANDIDATE":
            exec_receipt = {"status": "SHADOW_ONLY_NO_ORDER", "note": "Stage 3 shadow mode blocks order submission"}

        audit_entry = {
            "as_of_utc": now.isoformat(),
            "mode": self.state.mode,
            "decision": opp["decision"],
            "decision_sha256": opp["decision_sha256"],
            "blockers": opp["blockers"],
            "selected_opportunity": opp["selected_opportunity"],
            "execution": exec_receipt,
            "exit_action": exit_action,
        }
        self.state.decision_log.append(audit_entry)
        self.state.decision_log = self.state.decision_log[-500:]
        self._persist_tick_audit(audit_entry)
        self.save_state()
        if self.on_tick_event is not None:
            try:
                self.on_tick_event(audit_entry)
            except Exception:
                pass
        if self.on_risk_event is not None:
            try:
                self.on_risk_event(self.state.to_dict(), self.exec_mgr)
            except Exception:
                pass
        return audit_entry

    def poll_live_tick(self, at: datetime | None = None) -> dict:
        """Fetch live FYERS quotes/chains/depth (read-only) and drive one market tick."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if self.fyers is None or not self.fyers.has_credentials:
            self.state.consecutive_data_failures += 1
            self.state.errors.append("FYERS live client or credentials unavailable")
            return self.step_market_tick(at=now)

        n_bar = b_bar = None
        chains = None
        opt_quotes: dict[str, float] = {}
        try:
            quotes = self.fyers.get_quotes([SYMBOLS["NIFTY"], SYMBOLS["BANKNIFTY"]])
            start_dt = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
            avail_dt = start_dt + timedelta(minutes=1)
            nq = quotes.get(SYMBOLS["NIFTY"])
            bq = quotes.get(SYMBOLS["BANKNIFTY"])
            if nq and nq.get("ltp"):
                lp = float(nq["ltp"])
                n_bar = Bar(start_dt, avail_dt, lp, lp, lp, lp, int(nq.get("volume") or 0))
            if bq and bq.get("ltp"):
                lp = float(bq["ltp"])
                b_bar = Bar(start_dt, avail_dt, lp, lp, lp, lp, int(bq.get("volume") or 0))

            chains = {
                "NIFTY": self.fyers.get_option_chain("NIFTY", strikecount=8),
                "BANKNIFTY": self.fyers.get_option_chain("BANKNIFTY", strikecount=8),
            }
            if self.exec_mgr is not None and self.exec_mgr.active_position is not None:
                pos_sym = self.exec_mgr.active_position.option_symbol
                depth = self.fyers.get_depth(pos_sym)
                if depth.get("bid") is not None:
                    opt_quotes[pos_sym] = float(depth["bid"])
            self.state.consecutive_data_failures = 0
        except LiveDataError as exc:
            self.state.consecutive_data_failures += 1
            self.state.errors.append(str(exc))

        return self.step_market_tick(
            at=now,
            nifty_bar=n_bar,
            banknifty_bar=b_bar,
            option_chains=chains,
            option_quotes=opt_quotes,
        )

    def run_post_market(self, at: datetime | None = None, *, create_backup: bool = True) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        day = now.astimezone(IST).date().isoformat()
        reconcile_info = None
        trades_today: list[dict] = []
        net_pnl = Decimal("0.00")
        open_pos_dict = None
        cum_pnl = Decimal("0.00")

        if self.exec_mgr is not None:
            if self.exec_mgr.active_position is not None:
                self.exec_mgr.manage_open_position(None, now)
            try:
                reconcile_info = self.exec_mgr.reconcile(now)
            except Exception as exc:
                self.state.execution_failures += 1
                self.state.errors.append(f"EOD reconciliation error: {exc}")
                reconcile_info = {"reconciled": False, "reason": str(exc)}
            trades_today = [t for t in self.exec_mgr.completed_trades if t["closed_at_utc"].startswith(day)]
            net_pnl = sum((Decimal(t["net_pnl_inr"]) for t in trades_today), Decimal("0.00"))
            cum_pnl = self.exec_mgr.total_realized_pnl
            if self.exec_mgr.active_position is not None:
                open_pos_dict = {"option_symbol": self.exec_mgr.active_position.option_symbol}

        backup_info = None
        if create_backup:
            b_dest = self.var_root / "backups" / f"daily_{day}_{now.strftime('%H%M%S')}"
            try:
                backup_info = backup_full_system(self.var_root, b_dest)
            except Exception as exc:
                self.state.errors.append(f"Daily backup failed: {exc}")

        eod = build_eod_report(
            session_date=day,
            mode=self.state.mode,
            trades=trades_today,
            decision_log=self.state.decision_log,
            reconciliation=reconcile_info,
            backup_info=backup_info,
            operational_stats={
                "connection_failures": self.state.connection_failures,
                "execution_failures": self.state.execution_failures,
                "risk_interventions": self.state.risk_interventions,
                "data_quality_issues": self.state.consecutive_data_failures,
            },
            open_position=open_pos_dict,
            cumulative_realized_pnl=cum_pnl,
            generated_at=now,
        )
        # Preserve top-level summary fields expected by existing runtime/test consumers.
        report = {
            **eod,
            "starting_capital_inr": APPROVED_POLICY.starting_capital_inr,
            "trades_completed": len(trades_today),
            "net_pnl_inr": str(net_pnl.quantize(Decimal("0.01"))),
            "decisions_evaluated": len(self.state.decision_log),
            "reconciliation": reconcile_info,
            "backup": backup_info,
        }
        report["report_sha256"] = json_digest(report)
        self.state.daily_reports[day] = report
        self.state.post_market_done = True
        self.state.last_phase = "post_market"
        self.save_state()
        if self.on_eod_report is not None:
            try:
                self.on_eod_report(report)
            except Exception:
                pass
        return report

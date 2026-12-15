"""Unified Autonomous Market-Session Controller (Shadow & Controlled Paper Modes)."""

from __future__ import annotations

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .archive import json_digest
from .backup import backup_full_system, disk_health
from .contracts import session_contracts
from .execution import MegaBullExecutionError, PaperExecutionManager
from .history import IST, SYMBOLS
from .indicators import Bar, build_market_intelligence
from .live_data import FyersLiveClient, LiveDataError, check_connectivity, executable_quote, read_megabull_account
from .opportunity import score_opportunities
from .operations import operational_summary
from .session_evidence import ASSESSMENT_VERSION, assess, load_observations, record_observation, validate_chains
from .policy import APPROVED_POLICY
from .reporting import build_eod_report
from .schedule import market_phase
from .shadow_research import research_tick
from .strategies import Strategy, default_strategies


@contextmanager
def session_owner(root: Path):
    """One OS-held writer lease shared by all launch paths, released even on crash."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / "session.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("Another trading session owns this workspace. Use its dashboard controls.") from None
        yield


VALID_MODES = ("offline", "shadow", "paper")


def _read_paper_preflight(client, contracts):
    """Worker performs reads only. The session owner applies results and risk latches."""
    health, account = read_megabull_account(client)
    tokens = error = None
    if contracts is not None and health["connected"]:
        try:
            tokens = client.instrument_tokens(contracts)
        except MegaBullExecutionError as exc:
            error = str(exc)
        except Exception:
            error = "Instrument verification failed. Check both contract masters and re-check provider connectivity."
    return health, account, tokens, error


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
    pre_market_blockers: list[str] = field(default_factory=list)
    post_market_done: bool = False
    consecutive_data_failures: int = 0
    decision_log: list[dict] = field(default_factory=list)
    daily_reports: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    operational_events: list[dict] = field(default_factory=list)
    provider_health: dict = field(default_factory=dict)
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
            "pre_market_blockers": self.pre_market_blockers.copy(),
            "post_market_done": self.post_market_done,
            "consecutive_data_failures": self.consecutive_data_failures,
            "execution_failures": self.execution_failures,
            "risk_interventions": self.risk_interventions,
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
        self.lock = threading.RLock()
        self._restored = False
        self._prepared_mode = None
        self.last_entry_minute = None
        self.last_poll_minute = None
        self._attempt_minute = None
        self._attempt_count = 0
        self._pending_order = False
        self._verified = {}
        self.contracts = {}
        self.instrument_tokens = {}
        self._paper_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="megabull-preflight")
        self._paper_read = None
        self._master_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fyers-contracts")
        self._master_read = None
        self._master_day = None
        self._mapping_error = None
        self._research_lock = threading.Lock()
        self._research_pending = {}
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

    def _registry_rows(self):
        if not self.use_db:
            return {}
        from .catalog import _schema, database
        with database() as conn:
            _schema(conn, install=True, autonomous=True)
            rows = conn.execute("""SELECT strategy_id, strategy_version, lifecycle_state, parameters,
                                   qualification_sha256, qualification_report
                                   FROM trading_audit.strategy_registry""").fetchall()
        return {(sid, version): (state, params, sha, report) for sid, version, state, params, sha, report in rows}

    def _verify_report(self, report, strategy):
        payload = dict(report)
        sha = payload.pop("qualification_sha256", None)
        if (not sha or sha != json_digest(payload) or report.get("strategy_id") != strategy.strategy_id
                or report.get("strategy_version") != strategy.version or report.get("parameters") != strategy.parameters
                or report.get("data_fidelity") != "observed_option_series"
                or report.get("stage_a_eligible") is not True or report.get("status") != "STAGE_A_ELIGIBLE"
                or report.get("lifecycle_state") != "paper_entry_eligible"
                or not report.get("checks", {}).get("observed_option_data")
                or not all(value is True for value in report["checks"].values())):
            raise ValueError("Stage A identity, observed evidence, checks or digest invalid")
        if self._verified.get(strategy.strategy_id) != sha:
            sessions = report["evidence"]["sessions"]
            observations = load_observations(self.var_root / "live", sessions)
            if (not sessions or observations[3] != report["evidence"]
                    or not observations[0] or not observations[1] or not observations[2]
                    or assess(strategy, observations) != report):
                raise ValueError("Stage A evidence or replay mismatch")
            self._verified[strategy.strategy_id] = sha

    def register_qualified_strategy(self, qualification_report: dict) -> None:
        sid = qualification_report.get("strategy_id")
        strategy = next((s for s in self.strategies if s.strategy_id == sid), None)
        if strategy is None:
            raise ValueError("Unknown strategy")
        self._verify_report(qualification_report, strategy)
        self._persist_strategy_qualification(qualification_report)
        with self.lock:
            self.qualification_reports[sid] = qualification_report
            self.qualified_strategy_ids.add(sid)

    def load_qualifications(self):
        """A candidate, suspended, corrupt or unverifiable row never grants authorization."""
        self._verified.clear()
        self.qualified_strategy_ids.clear()
        self.qualification_reports.clear()
        try:
            rows = self._registry_rows()
        except Exception:
            self.state.errors.append("Qualification registry unavailable. Check local PostgreSQL.")
            return
        for strategy in self.strategies:
            sid = strategy.strategy_id
            row = rows.get((sid, strategy.version))
            if not row:
                continue
            state, params, sha, report = row
            try:
                if (params != strategy.parameters or not report or sha != report["qualification_sha256"]
                        or state != report["lifecycle_state"] or report["strategy_id"] != sid
                        or report["strategy_version"] != strategy.version or report["parameters"] != params
                        or report["stage_a_eligible"] != (state == "paper_entry_eligible")
                        or sha != json_digest({k: v for k, v in report.items() if k != "qualification_sha256"})):
                    raise ValueError
                if state == "paper_entry_eligible":
                    self._verify_report(report, strategy)
                    self.qualified_strategy_ids.add(sid)
                self.qualification_reports[sid] = report
            except Exception:
                self.state.errors.append(f"{sid} failed registry verification. Check version, checksums and FYERS evidence.")

    def qualify(self, strategies, *, changed_only=False):
        """CLI and dashboard share one observed-only qualification and registry writer."""
        with self._research_lock:
            observations = load_observations(self.var_root / "live")
            results = {}
            rows = self._registry_rows()
            if not self.use_db and observations[0]:
                raise ValueError("Configure PGDATABASE before evaluating a Stage A holdout")
            for strategy in strategies:
                sid = strategy.strategy_id
                existing = rows.get((sid, strategy.version))
                if existing and existing[0] not in ("candidate", "paper_entry_eligible"):
                    if changed_only:
                        continue
                    raise ValueError(f"{sid} registry lifecycle is restricted")
                prior = (existing[3] or {}) if existing else {}
                if prior.get("holdout_reserved"):
                    if changed_only:
                        continue
                    raise ValueError(f"{sid} holdout already reserved. Inspect the interrupted assessment.")
                if prior.get("walk_forward", {}).get("holdout_sessions"):
                    # A completed holdout is frozen for this registered version.
                    if sid not in self.qualification_reports:
                        raise ValueError(f"{sid} frozen report failed verification")
                    results[sid] = self.qualification_reports[sid]
                    continue
                if (changed_only and prior.get("assessment_version") == ASSESSMENT_VERSION
                        and prior.get("evidence") == observations[3] and prior.get("coverage") == observations[4]):
                    continue

                def reserve(days):
                    self._reserve_holdout(strategy, observations[3], days)

                report = assess(strategy, observations, before_holdout=reserve)
                if report["stage_a_eligible"]:
                    self.register_qualified_strategy(report)
                else:
                    with self.lock:
                        self.qualified_strategy_ids.discard(sid)
                        self.qualification_reports[sid] = report
                    if self.use_db:
                        self._persist_strategy_qualification(report)
                results[sid] = report
            return results

    def _reserve_holdout(self, strategy, evidence, days):
        """Commit before reading holdout results. Interrupted attempts remain locked to this version."""
        from psycopg.types.json import Jsonb
        from .catalog import database
        reservation = dict(holdout_reserved=True, evidence=evidence, sessions=days)
        with database() as conn:
            saved = conn.execute("""
                INSERT INTO trading_audit.strategy_registry
                    (strategy_id,strategy_version,lifecycle_state,parameters,qualification_report)
                VALUES (%s,%s,'candidate',%s,%s)
                ON CONFLICT (strategy_id,strategy_version) DO UPDATE SET qualification_report=EXCLUDED.qualification_report,
                    qualification_sha256=NULL, updated_at=clock_timestamp()
                WHERE strategy_registry.lifecycle_state='candidate'
                  AND strategy_registry.parameters=EXCLUDED.parameters
                  AND NOT COALESCE(strategy_registry.qualification_report ? 'holdout_reserved',false)
                  AND strategy_registry.qualification_report #> '{walk_forward,holdout_sessions}' IS NULL
                RETURNING strategy_id""", (strategy.strategy_id, strategy.version, Jsonb(strategy.parameters), Jsonb(reservation)))
            if not saved.fetchone():
                raise ValueError("Strategy version already reserved, frozen or restricted.")

    def _persist_strategy_qualification(self, report: dict) -> None:
        if not self.use_db:
            raise ValueError("PostgreSQL registry required for Stage A registration")
        try:
            from psycopg.types.json import Jsonb
            from .catalog import _schema, database

            with database() as conn:
                _schema(conn, install=True, autonomous=True)
                saved = conn.execute(
                    """INSERT INTO trading_audit.strategy_registry
                       (strategy_id, strategy_version, lifecycle_state, parameters, qualification_sha256, qualification_report)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (strategy_id, strategy_version) DO UPDATE SET
                         lifecycle_state = EXCLUDED.lifecycle_state,
                         parameters = EXCLUDED.parameters,
                         qualification_sha256 = EXCLUDED.qualification_sha256,
                         qualification_report = EXCLUDED.qualification_report,
                         updated_at = clock_timestamp()
                       WHERE strategy_registry.lifecycle_state IN ('candidate','paper_entry_eligible')
                         AND strategy_registry.qualification_report #> '{walk_forward,holdout_sessions}' IS NULL
                         AND (NOT COALESCE(strategy_registry.qualification_report ? 'holdout_reserved',false)
                              OR (strategy_registry.qualification_report->'evidence'=EXCLUDED.qualification_report->'evidence'
                                  AND strategy_registry.qualification_report->'sessions'=EXCLUDED.qualification_report #> '{walk_forward,holdout_sessions}'))
                       RETURNING strategy_id""",
                    (
                        report["strategy_id"],
                        report["strategy_version"],
                        report.get("lifecycle_state", "paper_entry_eligible"),
                        Jsonb(report.get("parameters", {})),
                        report.get("qualification_sha256"),
                        Jsonb(report),
                    ),
                )
                if not saved.fetchone():
                    raise ValueError("Restricted registry row")
        except Exception:
            raise ValueError("Cannot persist Stage A. Check registry access and lifecycle restrictions.") from None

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
            self.state.pre_market_passed = False
            self.state.errors.append("Audit DB sync failed. Check local PostgreSQL.")

    def save_state(self) -> None:
        self.var_root.mkdir(parents=True, exist_ok=True)
        mgr = self.exec_mgr
        risk = None if not mgr else {
            "session_day": mgr.session_day,
            "completed_today": mgr.completed_today,
            "daily_stop": mgr.daily_stop,
            "intervention_required": mgr.intervention_required,
            "realized_pnl_today": str(mgr.realized_pnl_today),
            "total_realized_pnl": str(mgr.total_realized_pnl),
            "completed_trades": mgr.completed_trades,
        }
        payload = {
            "state": self.state.to_dict(),
            "operational_events": self.state.operational_events,
            "provider_health": self.state.provider_health,
            "research_pending": self._research_pending,
            "risk": risk if mgr else getattr(self, "_saved_risk", None),
            "decisions": self.state.decision_log,
            "last_entry_minute": self.last_entry_minute,
            "pending_order": self._pending_order,
            "open_position": (
                self.exec_mgr.active_position.option_symbol if (self.exec_mgr and self.exec_mgr.active_position) else None
            ),
            "uncertain": self.exec_mgr.uncertain if self.exec_mgr else False,
            "saved_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        temp = self.state_file.with_suffix(".tmp")
        temp.write_text(json.dumps(payload), encoding="utf-8")
        temp.replace(self.state_file)

    def detect_uncertain_restart(self) -> bool:
        """Crash recovery: if prior run ended with an open position or uncertainty, lock entries."""
        if self._restored:
            return self.state.crash_uncertain
        self._restored = True
        if not self.state_file.is_file():
            return False
        try:
            prior = json.loads(self.state_file.read_text(encoding="utf-8"))
            state = prior["state"]
            self.state.operational_events = prior.get("operational_events", [])
            self.state.provider_health = prior.get("provider_health", {})
            self._research_pending = prior.get("research_pending", {})
            if self.state.operational_events and state["mode"] != self.state.mode:
                self.record_mode_change()
            self.state.errors.extend(state.get("errors", [])[-20:])
            for key in ("paused", "emergency_stop", "crash_uncertain", "active_session", "post_market_done"):
                setattr(self.state, key, state[key])
            self.state.execution_failures = int(state.get("execution_failures", 0) or 0)
            self.state.risk_interventions = int(state.get("risk_interventions", 0) or 0)
            if self.state.post_market_done:
                path = self.var_root / f"daily_report_{self.state.active_session}.json"
                if path.is_file():
                    report = json.loads(path.read_bytes())
                    sha = report.pop("report_sha256")
                    if sha != json_digest(report):
                        raise ValueError("Daily report digest mismatch")
                    self.state.daily_reports[self.state.active_session] = {**report, "report_sha256": sha}
            self.state.decision_log = prior.get("decisions", [])
            self.last_entry_minute = prior.get("last_entry_minute")
            self._saved_risk = prior.get("risk")
            if self._saved_risk and self.exec_mgr:
                for key in ("session_day", "completed_today", "daily_stop", "intervention_required", "completed_trades"):
                    setattr(self.exec_mgr, key, self._saved_risk[key])
                for key in ("realized_pnl_today", "total_realized_pnl"):
                    setattr(self.exec_mgr, key, Decimal(self._saved_risk[key]))
            if prior.get("open_position") or prior.get("uncertain") or prior.get("pending_order"):
                self.state.crash_uncertain = True
                self.state.errors.append("Uncertain prior shutdown. Reconcile paper account before resuming.")
        except (KeyError, TypeError, ValueError, OSError, ArithmeticError):
            self.state.crash_uncertain = True
            self.state.post_market_done = False
            self.state.errors.append("Invalid saved state. Verify risk ledger and reconcile before resuming.")
        return self.state.crash_uncertain

    def record_mode_change(self):
        self.state.operational_events.append(dict(kind="mode", mode=self.state.mode,
                                                  at_utc=datetime.now(timezone.utc).isoformat()))

    def record_connectivity(self, conn):
        """Checkpoint transitions before any optional Telegram delivery."""
        stamp = datetime.fromisoformat(conn["checked_utc"]) if conn.get("checked_utc") else datetime.now(timezone.utc)
        at = stamp.astimezone(timezone.utc).isoformat()
        changes = []
        with self.lock:
            for provider in ("fyers", "megabull"):
                info = conn.get(provider) or {}
                connected = info.get("connected")
                if type(connected) is not bool:
                    continue
                prev = self.state.provider_health.get(provider)
                if prev and at <= prev["checked_utc"]:
                    continue
                since = None
                if not connected:
                    since = prev["down_since"] if prev and not prev["connected"] else at
                    if info.get("configured") is False and not prev:
                        # An optional provider that was never configured has no measured outage.
                        continue
                self.state.provider_health[provider] = dict(connected=connected, checked_utc=at, down_since=since,
                                                          status=info.get("status"))
                if prev and connected == prev["connected"]:
                    continue
                kind = "outage"
                if connected:
                    kind = "baseline" if prev is None else "recovery"
                event = dict(kind=kind, provider=provider, at_utc=at, status=info.get("status"), mode=self.state.mode)
                if kind == "recovery":
                    event["downtime_seconds"] = (stamp - datetime.fromisoformat(prev["down_since"])).total_seconds()
                changes.append(event)
            if changes:
                self.state.operational_events.extend(changes)
                self.save_state()
        return changes

    def clear_crash_and_intervention(self, *, operator_note: str = "operator_verified") -> dict:
        if self.state.crash_uncertain and not self.exec_mgr:
            raise ValueError("MegaBull reconciliation required to clear uncertainty")
        if self.exec_mgr is not None:
            rec = self.exec_mgr.reconcile()
            if not rec["reconciled"]:
                raise ValueError("Cannot clear uncertainty while MegaBull reconciliation disagrees")
            self.exec_mgr.uncertain = False
            self.exec_mgr.intervention_required = False
        self.state.pre_market_passed = False
        self.state.crash_uncertain = False
        self.state.emergency_stop = False
        self.state.paused = False
        self.state.errors.append("Operator cleared intervention")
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
        self.save_state()
        if cancel_pending and self.state.mode == "paper" and self.exec_mgr is not None:
            try:
                orders = self.exec_mgr.client.get_orders().get("open", [])
                pos = self.exec_mgr.active_position
                pending_ids = [int(o["id"]) for o in orders if pos and pos.status == "PENDING_ENTRY"
                               and int(o["id"]) == pos.entry_order_id]
                if pending_ids and not getattr(pos, "cancel_requested", False):
                    pos.cancel_requested = True
                    self.exec_mgr.client.cancel_orders(pending_ids)
                    actions.append(f"cancelled_open_orders:{len(pending_ids)}")
            except Exception:
                self.state.crash_uncertain = True
                self.state.errors.append("Emergency cancellation uncertain. Check MegaBull.")
        self.save_state()
        if self.on_risk_event is not None:
            try:
                self.on_risk_event(self.state.to_dict(), self.exec_mgr)
            except Exception:
                pass
        return {"emergency_stop": True, "actions": actions}

    def invalidate_preflight(self):
        """Discard results belonging to a previous mode, session or explicit recheck."""
        self.state.pre_market_passed = False
        self.state.pre_market_blockers = []
        self._prepared_mode = None
        self.instrument_tokens = {}
        self._mapping_error = None
        if self._paper_read is not None:
            self._paper_read.cancel()
            self._paper_read = None

    def run_pre_market(self, at: datetime | None = None, *, background=False) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        phase = market_phase(now)
        self.state.pre_market_passed = False
        disk = disk_health(self.var_root)
        paper = self.state.mode == "paper"
        broker = self.exec_mgr.client if paper and self.exec_mgr else None
        conn = check_connectivity(self.fyers, now=now)
        crash_flagged = self.detect_uncertain_restart()

        reconcile_info = None
        blockers = []
        if not phase["is_trading_day"]:
            blockers.append("Outside a scheduled trading session.")
        if not disk["healthy"]:
            blockers.append("Insufficient disk space for session evidence.")
        if self.state.mode != "offline" and not conn["ready_for_shadow"]:
            blockers.append(conn["fyers"]["error"])
        if self.fyers and self.fyers._managed and phase["is_trading_day"] and not self.contracts:
            today = now.astimezone(IST).date()
            try:
                if self._master_read is None or self._master_day != today:
                    self._master_day = today
                    self._master_read = self._master_worker.submit(session_contracts, self.var_root / "contracts", today)
                if not background or self._master_read.done():
                    if self._master_day == today:
                        self.contracts = self._master_read.result()
                    self._master_read = None
            except Exception:
                self._master_read = None
                self.state.errors.append("Verified FYERS contract master unavailable. Qualification blocked.")
        account = None
        if not paper:
            conn["megabull"] = dict(configured=bool(self.exec_mgr), connected=None, status="not_required", error=None)
        if paper and broker:
            if self._paper_read is None:
                contracts = None
                if (self.contracts and conn["ready_for_shadow"] and phase["is_trading_day"]
                        and not self.instrument_tokens and not self._mapping_error):
                    contracts = {ticker: spec for ticker, spec in self.contracts.items()
                                 if spec["expiry"] >= phase["session"]}
                self._paper_read = self._paper_worker.submit(_read_paper_preflight, broker, contracts)
            if background and not self._paper_read.done():
                conn["megabull"] = dict(configured=True, connected=False, status="checking",
                                        error="Waiting for MegaBull account and instrument checks.")
            else:
                health, account, tokens, mapping_error = self._paper_read.result()
                self._paper_read = None
                conn["megabull"] = health
                conn["ready_for_paper"] = conn["ready_for_shadow"] and health["connected"]
                if tokens:
                    self.instrument_tokens = tokens
                if mapping_error:
                    self._mapping_error = mapping_error
        if paper:
            if not conn["megabull"]["connected"]:
                blockers.append(conn["megabull"]["error"])
            else:
                try:
                    reconcile_info = self.exec_mgr.reconcile(now, account_reads=account)
                    if not reconcile_info["reconciled"]:
                        self.state.crash_uncertain = True
                except MegaBullExecutionError as exc:
                    blockers.append(str(exc))
                except Exception:
                    blockers.append("MegaBull reconciliation failed. Verify today's orders and positions.")

        if paper and phase["is_trading_day"]:
            if not self.contracts:
                blockers.append("Paper mapping requires the verified FYERS contract master for this session.")
            elif self._mapping_error:
                blockers.append(self._mapping_error)
            elif conn["ready_for_paper"] and not self.instrument_tokens:
                blockers.append("Waiting for a verified MegaBull option mapping for this session.")
        if self.state.crash_uncertain:
            blockers.append("Reconcile the paper account and clear the uncertainty latch.")
        if self.state.emergency_stop:
            blockers.append("Emergency stop is active.")
        for message in blockers:
            if message not in self.state.pre_market_blockers:
                self.state.errors.append(f"{now.isoformat()} [{self.state.mode}] {message}")
        self.state.pre_market_blockers = blockers
        ready = not blockers
        self.state.active_session = phase["session"]
        self.state.pre_market_passed = ready
        self._prepared_mode = self.state.mode
        self.state.last_phase = "pre_market"
        self.state.last_heartbeat_utc = now.isoformat()
        self.save_state()
        return {
            "phase": "pre_market",
            "ready": ready,
            "blockers": blockers.copy(),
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
        data_error: str | None = None,
        observation_attempt: dict | None = None,
        risk_action: dict | None = None,
        risk_checked: bool = False,
        realtime: bool = False,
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
        exit_action = risk_action
        if not risk_checked and self.state.mode == "paper" and self.exec_mgr and self.exec_mgr.active_position:
            sym = self.exec_mgr.active_position.option_symbol
            bid = (option_quotes or {}).get(sym)
            exit_action = self.exec_mgr.manage_open_position(bid, now)

        # Priority 2: Ingest validated market bars.
        for bar, history in ((nifty_bar, self.nifty_bars), (banknifty_bar, self.banknifty_bars)):
            if bar and bar.available_at_utc <= now and (not history or bar.start_utc > history[-1].start_utc):
                history.append(bar)
        self.latest_option_chains = option_chains or {}

        # Priority 3: Build Market Intelligence.
        intel = build_market_intelligence(self.nifty_bars[-240:], self.banknifty_bars[-240:], now)
        self.latest_intel = intel

        # Priority 4: Score opportunities only if entries are allowed.
        portfolio_state = None
        if self.state.mode == "paper" and self.exec_mgr is not None:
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
        if data_error:
            block_reasons.append(data_error)
        if self.state.mode == "offline":
            block_reasons.append("offline")
        if self.state.mode == "paper":
            if (not self.state.pre_market_passed or self._prepared_mode != "paper"
                    or self.state.active_session != phase["session"]):
                block_reasons.append("pre_market_checks_required")
            if not self.exec_mgr:
                block_reasons.append("paper_execution_manager_unavailable")
            if not self.contracts or not self.instrument_tokens:
                block_reasons.append("verified_contract_mapping_required")
            if not phase["entries_window_open"]:
                block_reasons.append("entries_closed")
            if not self.nifty_bars or not self.banknifty_bars or any(
                    bars[-1].start_utc + timedelta(minutes=1) != now.replace(second=0, microsecond=0)
                    for bars in (self.nifty_bars, self.banknifty_bars)):
                block_reasons.append("fresh_completed_bars_required")
            try:
                validate_chains(self.latest_option_chains, now)
            except (ValueError, TypeError, KeyError):
                block_reasons.append("fresh_observed_chains_required")
            if self.last_entry_minute == now.replace(second=0, microsecond=0).isoformat():
                block_reasons.append("duplicate_entry_minute")
        if self.state.paused:
            block_reasons.append("runtime_paused")
        if self.state.emergency_stop:
            block_reasons.append("emergency_stop_active")
        if self.state.crash_uncertain:
            block_reasons.append("crash_uncertainty_requires_approval")
        if self.state.consecutive_data_failures >= 3:
            block_reasons.append("connectivity_or_data_unreliable")

        if self.state.mode == "paper":
            candidate_pool = [s for s in self.strategies if s.strategy_id in self.qualified_strategy_ids
                              and s.strategy_id in self._verified]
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
        if not block_reasons and self.state.mode == "paper" and opp["decision"] == "TRADE CANDIDATE":
            sel = opp["selected_opportunity"]
            sid = sel["strategy_id"]
            try:
                row = self._registry_rows()[(sid, sel["strategy_version"])]
                if (row[0] != "paper_entry_eligible" or row[2] != self._verified[sid]
                        or row[3] != self.qualification_reports[sid] or row[1] != row[3]["parameters"]
                        or not any(s.strategy_id == sid and s.version == sel["strategy_version"]
                                   and s.parameters == row[1] for s in eligible_strats)):
                    raise ValueError
            except Exception:
                block_reasons.append("strategy_registry_reverification_failed")
                self.qualified_strategy_ids.discard(sid)
            if not block_reasons:
                try:
                    if not self.exec_mgr.reconcile(now)["reconciled"]:
                        raise ValueError
                except Exception:
                    self.state.pre_market_passed = False
                    block_reasons.append("paper_reconciliation_required")
            token = self.instrument_tokens.get(sel["option_symbol"])
            spec = self.contracts.get(sel["option_symbol"])
            if (not token or sel.get("instrument_token") != token or not spec or sel.get("strike") != spec["strike"]
                    or sel.get("lot_size") != spec["lot_size"] or sel.get("expiry") != spec["expiry"]):
                block_reasons.append("verified_megabull_instrument_mapping_required")
            if realtime and datetime.now(timezone.utc).replace(second=0, microsecond=0) != now.replace(second=0, microsecond=0):
                block_reasons.append("decision_minute_elapsed")
        if block_reasons:
            opp["blockers"] = sorted(set(opp["blockers"] + block_reasons))
            opp["decision"] = "NO TRADE"
            opp["selected_opportunity"] = None

        exec_receipt = None
        if self.state.mode == "paper" and self.exec_mgr is not None and opp["decision"] == "TRADE CANDIDATE":
            self.last_entry_minute = now.replace(second=0, microsecond=0).isoformat()
            intent = str(uuid.uuid5(uuid.NAMESPACE_URL, f"paper:{self.last_entry_minute}"))
            self._pending_order = True
            self.save_state()
            try:
                exec_receipt = self.exec_mgr.submit_entry(opp, intent_id=intent, at=now)
            except Exception:
                self.exec_mgr.uncertain = True
                self.state.crash_uncertain = True
                self.state.execution_failures += 1
                exec_receipt = {"status": "UNCERTAIN", "intent_id": intent}
            self._pending_order = False
        elif self.state.mode == "shadow" and opp["decision"] == "TRADE CANDIDATE":
            exec_receipt = {"status": "SHADOW_ONLY_NO_ORDER", "note": "Stage 3 shadow mode blocks order submission"}

        audit_entry = {
            "as_of_utc": now.isoformat(),
            "mode": self.state.mode,
            "decision": opp["decision"],
            "signals_considered": opp.get("signals_considered", []),
            "rejected_alternatives": opp.get("rejected_alternatives", []),
            "blockers": opp["blockers"],
            "selected_opportunity": opp["selected_opportunity"],
            "execution": exec_receipt,
            "exit_action": exit_action,
        }
        if observation_attempt:
            audit_entry["observation_attempt"] = observation_attempt
        reasons = set(block_reasons)
        if self.state.mode != "paper":
            reasons.add("mode_disables_entries")
        reasons.update(b for b in opp["blockers"] if b.startswith(("portfolio_", "max_", "daily_", "drawdown_", "market_shock_")))
        reasons = sorted(reasons)
        prior_gate = next((e for e in reversed(self.state.operational_events) if e["kind"] in ("entry_gate", "mode")), {})
        if (prior_gate.get("reasons") != reasons or prior_gate.get("session") != phase["session"]):
            self.state.operational_events.append(dict(kind="entry_gate", mode=self.state.mode, at_utc=now.isoformat(),
                                                      session=phase["session"], reasons=reasons))
        current_bars = all(bars and bars[-1].start_utc + timedelta(minutes=1) == now.replace(second=0, microsecond=0)
                           for bars in (self.nifty_bars, self.banknifty_bars))
        try:
            audit_entry["research"] = research_tick(now, intel, self.strategies,
                                                    self.latest_option_chains if current_bars else {}, self._research_pending)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            audit_entry["research"] = dict(kind="hypothetical_research", status="invalid_research_inputs")
        audit_entry["decision_sha256"] = json_digest(audit_entry)
        self.state.decision_log.append(audit_entry)
        # Keep all attempts for the current session, including failed reads followed by a fresh retry.
        self.state.decision_log = self.state.decision_log[-800:]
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

    def monitor_position(self, now):
        """Risk processing runs before history, even with failed checks or paused entries."""
        mgr = self.exec_mgr
        if self.state.mode != "paper" or not mgr or not mgr.active_position:
            return None
        pos = mgr.active_position
        mandatory = market_phase(now)["square_off_required"]
        bid = None
        if not mandatory and self.fyers and self.fyers.has_credentials:
            try:
                with self.fyers.lock:
                    bid = self.fyers.get_depth(pos.option_symbol)["bid"]
                if not bid or float(bid) <= 0:
                    raise ValueError
            except Exception:
                bid = None
                self.state.errors.append("Position bid unavailable. Verify paper risk immediately.")
        try:
            if pos.status == "OPEN":
                mgr.reconcile(now)
            if mandatory and pos.status == "PENDING_ENTRY":
                mgr.reconcile(now)
                if mgr.active_position is pos and pos.status == "PENDING_ENTRY":
                    if not getattr(pos, "cancel_requested", False):
                        pos.cancel_requested = True
                        mgr.client.cancel_orders([pos.entry_order_id])
                    return {"action": "awaiting_entry_cancellation"}
                if not mgr.active_position:
                    return {"action": "entry_closed"}
            if pos.status == "EXIT_UNCERTAIN":
                mgr.reconcile(now)
                return {"action": "operator_reconciliation_required"}
            return mgr.manage_open_position(bid, now)
        except Exception:
            mgr.uncertain = True
            self.state.crash_uncertain = True
            self.state.execution_failures += 1
            self.state.errors.append("Paper risk action uncertain. Reconcile MegaBull immediately.")
            return {"action": "operator_reconciliation_required"}
        finally:
            self.save_state()

    def _follow_research_depth(self, chains, now):
        """Follow up to two unique selected strikes per tick after they move out of the nearest chain."""
        if now.second >= 45:
            return
        with self.lock:
            pending = list(self._research_pending.values())
            contracts = dict(self.contracts)
        observed = {row["symbol"] for chain in chains.values() for row in chain["contracts"]}
        tracked = {row["symbol"] for chain in chains.values() for row in chain.get("exit_marks", [])}
        prior_minute = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
        fetched = 0
        for study in pending:
            if fetched >= 2:
                return
            symbol = study["symbol"]
            spec = contracts.get(symbol)
            if (symbol in observed or symbol in tracked or not spec or spec["fy_token"] != study["fy_token"]
                    or spec["master_sha256"] != study["master_sha256"]
                    or datetime.fromisoformat(study["last_minute"]) != prior_minute):
                continue
            name = next((n for n in SYMBOLS if symbol.startswith("NSE:" + n)), None)
            if not name or name not in chains:
                continue
            try:
                depth = self.fyers.get_depth(symbol)
                row = {**depth, **spec, "side": symbol[-2:]}
                if depth["symbol"] == symbol and executable_quote(row, name):
                    chains[name].setdefault("exit_marks", []).append(row)
                    tracked.add(symbol)
                    fetched += 1
            except (LiveDataError, OSError, ValueError, KeyError, TypeError):
                self.state.errors.append("FYERS follow-up depth unavailable for a hypothetical selection.")

    def poll_live_tick(self, at: datetime | None = None) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        started = now
        failure = None
        with self.lock:
            action = self.monitor_position(now)
            mode = self.state.mode
        minute = now.replace(second=0, microsecond=0)
        chains = {}
        error = None
        try:
            if not self.fyers or not self.fyers.has_credentials:
                raise LiveDataError("FYERS credentials unavailable")
            with self.fyers.lock:
                if at is None:
                    now = datetime.now(timezone.utc)
                    minute = now.replace(second=0, microsecond=0)
                bars = {name: self.fyers.completed_bars(name, now) for name in SYMBOLS}
                if any(not history for history in bars.values()):
                    raise LiveDataError("Waiting for first completed session minute")
                with self.lock:
                    self.nifty_bars = bars["NIFTY"][-240:]
                    self.banknifty_bars = bars["BANKNIFTY"][-240:]
                    contracts_snap = dict(self.contracts)
                    tokens_snap = dict(self.instrument_tokens)
                    has_pending = bool(self._research_pending)
                chains = {name: self.fyers.executable_chain(name, bars[name][-1].close) for name in SYMBOLS}
                for name, chain in chains.items():
                    for contract in chain["contracts"]:
                        symbol = contract["symbol"]
                        spec = contracts_snap.get(symbol)
                        if (spec and spec["expiry"] >= now.astimezone(IST).date().isoformat()
                                and symbol.startswith("NSE:" + name) and symbol.endswith(contract["side"])
                                and spec["strike"] == contract["strike"]
                                and spec["fy_token"] == str(contract["fy_token"])):
                            contract.update(spec)
                            contract["instrument_token"] = tokens_snap.get(symbol)
                if has_pending and self.last_poll_minute != minute:
                    self._follow_research_depth(chains, now)
                # Use actual receipt time in production, never the request start time.
                if at is None:
                    now = datetime.now(timezone.utc)
                if minute != now.replace(second=0, microsecond=0):
                    raise LiveDataError("Observation crossed a minute boundary")
                if self.last_poll_minute != minute:
                    paired = chains
                    if self.fyers._managed:
                        paired = {}
                        for name, chain in chains.items():
                            verified = [c for c in chain["contracts"] if c.get("master_sha256")]
                            if {c["side"] for c in verified} != {"CE", "PE"}:
                                raise LiveDataError(f"{name} lacks verified CE and PE depth from the session master")
                            paired[name] = {**chain, "contracts": verified}
                    record_observation(self.fyers, bars, paired, now)
                    self.last_poll_minute = minute
                else:
                    validate_chains(chains, now)
            self.state.consecutive_data_failures = 0
        except Exception as exc:
            chains = {}
            self.state.consecutive_data_failures += 1
            error = "live_evidence_missing_or_stale"
            failure = str(exc) if isinstance(exc, LiveDataError) else "Invalid FYERS candle history or option book. Check gaps and permissions."
            self.state.errors.append(failure)
        with self.lock:
            if mode != self.state.mode:
                error = "mode_changed_during_poll"
            if at is None:
                now = datetime.now(timezone.utc)
            return self.step_market_tick(at=now, option_chains=chains, data_error=error,
                                         observation_attempt=dict(started_utc=started.isoformat(), requested_minute=minute.isoformat(),
                                                                  finished_utc=now.isoformat(), failure=failure),
                                         risk_action=action, risk_checked=True, realtime=at is None)

    def advance_session(self, at: datetime | None = None, *, create_backup=True):
        """Run one calendar cycle. The live loop calls this even on idle days."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        phase = market_phase(now)
        session, name = phase["session"], phase["phase"]
        self.detect_uncertain_restart()
        with self.lock:
            if self.state.active_session != session:
                self.state.active_session = session
                self.state.pre_market_passed = self.state.post_market_done = False
                self.state.consecutive_data_failures = 0
                self.state.decision_log.clear()
                self._research_pending.clear()
                self.nifty_bars.clear()
                self.banknifty_bars.clear()
                self.latest_intel = None
                self.latest_option_chains.clear()
                self.contracts.clear()
                if self._master_read is not None:
                    self._master_read.cancel()
                    self._master_read = None
                self._master_day = None
                self.invalidate_preflight()
            if self.exec_mgr:
                self.exec_mgr._roll_session_if_needed(now)
            self.state.last_phase = name
            self.state.last_heartbeat_utc = now.isoformat()
            self.state.errors = self.state.errors[-50:]
            if self.state.mode == "offline" or name in ("before_open", "non_trading_day"):
                return None
            if name == "closed":
                if not self.state.post_market_done:
                    return self.run_post_market(now, create_backup=create_backup)
                if self.exec_mgr and self.exec_mgr.active_position:
                    result = self.monitor_position(now)
                    if not self.exec_mgr.active_position:
                        return self.run_post_market(now, create_backup=False)
                    return result
                return None
            active = bool(self.exec_mgr and self.exec_mgr.active_position)
            minute = now.replace(second=0, microsecond=0)
            if self._attempt_minute != minute:
                self._attempt_minute = minute
                self._attempt_count = 0
            already_polled = self.last_poll_minute == minute or self._attempt_count >= 2
            if already_polled and self._prepared_mode == self.state.mode:
                return self.monitor_position(now)
            try:
                if self.fyers and self.fyers.refresh_credentials():
                    self.state.pre_market_passed = False
            except Exception:
                self.state.pre_market_passed = False
                self.state.errors.append("FYERS credentials could not be refreshed.")
            if (not active and name != "square_off_window"
                    and (not self.state.pre_market_passed or self._prepared_mode != self.state.mode
                         or (self.fyers and self.fyers._managed and not self.contracts))):
                try:
                    self.run_pre_market(now, background=True)
                    self.state.last_phase = name
                except Exception:
                    self.state.pre_market_passed = False
                    self.state.pre_market_blockers = ["Pre-market checks interrupted. Re-check provider connectivity."]
                    self.state.errors.extend(self.state.pre_market_blockers)
            if name == "pre_market":
                return None
            if name == "open" and now < datetime.fromisoformat(phase["open_ist"]) + timedelta(minutes=1):
                return self.monitor_position(now)
            if already_polled:
                return self.monitor_position(now)
            self._attempt_count += 1
        return self.poll_live_tick(at=at)

    def clear_stale_backup_warnings(self) -> None:
        """Clear stale daily backup failure warnings after a verified backup or recovery succeeds."""
        with self.lock:
            self.state.errors = [e for e in self.state.errors if "Daily backup failed" not in e]

    def run_post_market(self, at: datetime | None = None, *, create_backup: bool = True) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        day = now.astimezone(IST).date().isoformat()
        reconcile_info = None
        trades_today: list[dict] = []
        net_pnl = Decimal("0.00")
        open_pos_dict = None
        cum_pnl = Decimal("0.00")

        if self.exec_mgr is not None:
            self.monitor_position(now)
            try:
                reconcile_info = self.exec_mgr.reconcile(now)
            except Exception as exc:
                self.state.execution_failures += 1
                self.state.errors.append("EOD reconciliation failed. Verify MegaBull.")
                reconcile_info = {"reconciled": False, "reason": "broker_reconciliation_failed"}
            trades_today = [
                t for t in self.exec_mgr.completed_trades
                if datetime.fromisoformat(t["closed_at_utc"]).astimezone(IST).date().isoformat() == day
            ]
            net_pnl = sum((Decimal(t["net_pnl_inr"]) for t in trades_today), Decimal("0.00"))
            cum_pnl = self.exec_mgr.total_realized_pnl
            if self.exec_mgr.active_position is not None:
                open_pos_dict = {"option_symbol": self.exec_mgr.active_position.option_symbol}

        backup_info = self.state.daily_reports.get(day, {}).get("backup")
        if create_backup:
            b_dest = self.var_root / "backups" / f"daily_{day}_{now.strftime('%H%M%S')}"
            try:
                from .catalog import database
                backup_info = backup_full_system(self.var_root, b_dest, db_conn_factory=database if self.use_db else None)
                self.clear_stale_backup_warnings()
            except Exception as exc:
                self.state.errors.append("Daily backup failed. Check disk and local PostgreSQL.")

        dest = self.var_root / f"daily_report_{day}.json"
        if dest.is_file() and not self.state.decision_log and not trades_today and open_pos_dict is None:
            try:
                existing = json.loads(dest.read_bytes())
                sha = existing.get("report_sha256")
                body = {k: v for k, v in existing.items() if k != "report_sha256"}
                is_provisional = existing.get("report_status") == "PROVISIONAL_RECONCILIATION_INCOMPLETE"
                just_reconciled = bool(reconcile_info and reconcile_info.get("reconciled"))
                if (sha == json_digest(body)
                        and (existing.get("decisions_evaluated", 0) > 0 or existing.get("trades_completed", 0) > 0)
                        and not (is_provisional and just_reconciled)):
                    self.state.daily_reports[day] = existing
                    self.state.post_market_done = True
                    self.state.last_phase = "post_market"
                    self.save_state()
                    return existing
            except (OSError, ValueError, TypeError):
                pass

        ops = operational_summary(self.state.operational_events, day, now)
        evidence = load_observations(self.var_root / "live", [day])[-1]
        studies = [d.get("research", {}) for d in self.state.decision_log]
        eod = build_eod_report(
            session_date=day,
            mode=self.state.mode,
            trades=trades_today,
            decision_log=self.state.decision_log,
            reconciliation=reconcile_info,
            backup_info=backup_info,
            operational_stats={
                "connection_failures": ops["connection_failures"],
                "downtime_seconds": ops["downtime_seconds"],
                "execution_failures": self.state.execution_failures,
                "risk_interventions": self.state.risk_interventions,
                "data_quality_issues": sum("live_evidence_missing_or_stale" in d["blockers"] for d in self.state.decision_log),
            },
            open_position=open_pos_dict,
            cumulative_realized_pnl=cum_pnl,
            generated_at=now,
        )
        # Preserve top-level summary fields expected by existing runtime/test consumers.
        report = {
            **eod,
            "provider_operations": ops,
            "evidence_coverage": evidence,
            "hypothetical_research": dict(
                evaluations=sum(len(r.get("strategies", [])) for r in studies),
                signals=sum(len(s["signals"]) for r in studies for s in r.get("strategies", [])),
                selected=sum(bool(s["selected"]) for r in studies for s in r.get("strategies", [])),
                outcomes=[o for r in studies for o in r.get("outcomes", [])],
                unresolved_at_close=len(self._research_pending)),
            "starting_capital_inr": APPROVED_POLICY.starting_capital_inr,
            "trades_completed": len(trades_today),
            "net_pnl_inr": str(net_pnl.quantize(Decimal("0.01"))),
            "decisions_evaluated": len(self.state.decision_log),
            "reconciliation": reconcile_info,
            "backup": backup_info,
        }
        report.pop("report_sha256", None)
        report["report_sha256"] = json_digest(report)
        self.var_root.mkdir(parents=True, exist_ok=True)
        dest = self.var_root / f"daily_report_{day}.json"
        temp = dest.with_suffix(".tmp")
        temp.write_text(json.dumps(report), encoding="utf-8")
        temp.replace(dest)
        if self.use_db:
            try:
                from .catalog import database, _schema
                from psycopg.types.json import Jsonb
                with database() as conn:
                    _schema(conn, install=True, autonomous=True)
                    conn.execute("""INSERT INTO trading_audit.daily_report(session_date, report_sha256, report)
                                    VALUES (%s, %s, %s) ON CONFLICT (session_date) DO UPDATE SET
                                    report_sha256=EXCLUDED.report_sha256, report=EXCLUDED.report
                                    WHERE daily_report.report->>'report_status' = 'PROVISIONAL_RECONCILIATION_INCOMPLETE' """,
                                 (day, report["report_sha256"], Jsonb(report)))
            except Exception:
                self.state.errors.append("Daily report saved locally. PostgreSQL sync failed.")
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

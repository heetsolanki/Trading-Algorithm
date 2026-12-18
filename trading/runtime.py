"""Unified Autonomous Market-Session Controller (Shadow & Controlled Paper Modes)."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from .archive import digest, json_digest
from .costs import policy_fingerprint
from .backup import backup_full_system, disk_health
from .contracts import session_contracts
from .execution import TrackedPosition, MegaBullExecutionError, MegaBullNetworkError, PaperExecutionManager
from .paper_ledger import evaluate_forward, record_close, reserve_entry
from .history import IST, SYMBOLS
from .indicators import Bar, build_market_intelligence
from .live_data import FyersLiveClient, LiveDataError, check_connectivity, executable_quote, read_megabull_account
from .option_confirmation import PremiumHistory
from .opportunity import score_opportunities
from .operations import operational_summary
from .session_evidence import ASSESSMENT_VERSION, assess, load_observations, record_observation, validate_chains
from .policy import APPROVED_POLICY
from .progress import inventory_summary, qualification_snapshot
from .reporting import build_eod_report
from .schedule import market_phase
from .shadow_research import research_tick
from .strategies import Strategy, default_strategies, paper_registration
from .validation import DEFAULT_CRITERIA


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


def _read_paper_preflight(client, contracts, progress):
    """Worker performs reads only. The session owner applies results and risk latches."""
    def reading(operation, attempt):
        progress["current"] = (operation, attempt)

    health, account = read_megabull_account(client, on_read=reading)
    tokens = error = None
    retryable = False
    if contracts is not None and health["connected"]:
        reading("instruments", 1)
        try:
            tokens = client.instrument_tokens(contracts)
        except MegaBullExecutionError as exc:
            error = str(exc)
            retryable = isinstance(exc, MegaBullNetworkError) or exc.http_status in (429, 500, 502, 503, 504)
        except Exception:
            error = "Instrument verification failed. Check both contract masters and re-check provider connectivity."
    return health, account, tokens, error, retryable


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
    pre_market_checks: dict = field(default_factory=dict)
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
            "pre_market_checks": self.pre_market_checks.copy(),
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
        self._checkpoint_invalid = False
        self._restored = False
        self._prepared_mode = None
        self.last_entry_minute = None
        self.last_poll_minute = None
        self._attempt_minute = None
        self._attempt_count = 0
        self._pending_order = False
        self._saved_position = None
        self._verified = {}
        self.contracts = {}
        self.instrument_tokens = {}
        self._paper_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="megabull-preflight")
        self._paper_read = None
        self._paper_progress = {}
        self._preflight_fyers = None
        self._preflight_trigger = "startup"
        self._master_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fyers-contracts")
        self._master_read = None
        self._master_day = None
        self._mapping_error = None
        self._mapping_retry_at = None
        self._audit_pending = []
        self._registry_retry = False
        self.forward_reports = {}
        self.assessment_status = {}
        self.assessment_time = {}
        self._ledger_count = 0
        self._next_eod_retry = None
        self._eod_retries = 0
        self._research_lock = threading.Lock()
        self._research_pending = {}
        self.research_portfolios = {}
        self.premium_history = PremiumHistory()
        self.strategies: list[Strategy] = list(strategies) if strategies is not None else default_strategies()
        self.experimental_reports = {}
        self.entry_intent = None
        self.closing_assessments = {}
        self.on_closing_assessment = None
        self.qualified_strategy_ids: set[str] = set()
        self.qualification_reports: dict[str, dict] = {}
        self.fyers = fyers_client
        self.exec_mgr = execution_manager
        if self.exec_mgr:
            self.exec_mgr.before_exit = self.save_state
            self.exec_mgr.on_account_change = self._capture_account
        self.var_root = var_root
        self.use_db = bool(os.environ.get("PGDATABASE")) if use_db is None else use_db
        self.nifty_bars: list[Bar] = []
        self.banknifty_bars: list[Bar] = []
        self.position_mark = None
        self.latest_intel: dict | None = None
        self.latest_option_chains: dict[str, dict] = {}
        self.state_file = var_root / "runtime_state.json"
        self.on_tick_event = None
        self.on_eod_report = None
        self.on_risk_event = None

    def _capture_account(self, orders, positions, now):
        from .account_review import preserve_account
        try:
            preserve_account(self.var_root / "incident_evidence", orders, positions, now)
        except OSError:
            self.state.crash_uncertain = True
            self.state.errors.append("Account evidence storage unavailable. Inspect disk access before clearance.")

    @property
    def paper_strategy_ids(self):
        return set(self.experimental_reports) | self.qualified_strategy_ids.intersection(self._verified)

    def _allow_candidate(self, strategy, report):
        sid = strategy.strategy_id
        if (self.use_db and report.get("status") in ("INSUFFICIENT DATA", "REJECTED")
                and not report.get("coverage", {}).get("rejected_snapshots")
                and not report.get("holdout_reserved") and report.get("stage_a_eligible") is False):
            self.experimental_reports[sid] = report["qualification_sha256"]
        else:
            self.experimental_reports.pop(sid, None)

    def _registry_rows(self, *, enroll=False):
        if not self.use_db:
            return {}
        from .catalog import _schema, database
        with database() as conn:
            _schema(conn, install=True, autonomous=True)
            if enroll:
                from psycopg.types.json import Jsonb
                library = {s.strategy_id: s for s in default_strategies()}
                for strategy in self.strategies:
                    reference = library.get(strategy.strategy_id)
                    if (reference is None or type(strategy) is not type(reference) or strategy.version != reference.version
                            or strategy.parameters != reference.parameters):
                        continue
                    registration = paper_registration(strategy, policy_fingerprint())
                    conn.execute("""INSERT INTO trading_audit.strategy_registry
                                 (strategy_id,strategy_version,lifecycle_state,parameters,qualification_report)
                                 VALUES (%s,%s,'candidate',%s,%s) ON CONFLICT DO NOTHING""",
                                 (strategy.strategy_id, strategy.version, Jsonb(strategy.parameters), Jsonb(registration)))
            rows = conn.execute("""SELECT strategy_id, strategy_version, lifecycle_state, parameters,
                                   qualification_sha256, qualification_report, updated_at
                                   FROM trading_audit.strategy_registry""").fetchall()
        self.assessment_time = {(r[0], r[1]): r[6].isoformat() for r in rows if r[4]}
        return {(r[0], r[1]): r[2:6] for r in rows}

    @contextmanager
    def _entry_registry_guard(self, sid, version, expected, intent, authorization):
        """Serialize the final paper write with registry transitions and operator restrictions."""
        if not self.use_db:
            yield
            return
        from .catalog import database
        with database() as conn:
            row = conn.execute("""SELECT lifecycle_state, parameters, qualification_sha256, qualification_report
                                  FROM trading_audit.strategy_registry WHERE strategy_id=%s AND strategy_version=%s
                                  FOR SHARE NOWAIT""", (sid, version)).fetchone()
            if row != expected:
                raise ValueError("Paper authorization changed during preflight")
            # Commit the claim before transmission, retaining the registry lock until acknowledgement.
            with database() as journal:
                reserve_entry(journal, intent, authorization)
            yield

    def _forward_check(self, sid, version, sha):
        if not self.use_db:
            return True
        from .catalog import database
        with database() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            report = evaluate_forward(conn, sid, version, sha)
            if self.exec_mgr:
                claims = conn.execute("SELECT intent_id FROM trading_audit.paper_entry_intent").fetchall()
                accounted = set(self.exec_mgr.submitted_intents) | {t["intent_id"] for t in self.exec_mgr.completed_trades}
                if any(str(row[0]) not in accounted for row in claims):
                    raise ValueError("Reserved paper intent has no local receipt. Reconcile before entry.")
                reviews = conn.execute("""SELECT DISTINCT ON (payload->>'session') payload,decision_sha256
                    FROM trading_audit.decision_audit WHERE decision='EXTERNAL_ACCOUNT_REVIEW'
                    ORDER BY payload->>'session', as_of_utc DESC""").fetchall()
                if (any(json_digest(payload) != sha for payload, sha in reviews)
                        or {payload["session"]: payload for payload, _ in reviews} != self.exec_mgr.external_reviews):
                    raise ValueError("External account review disagrees with checkpoint. Verify recovery records.")
                recorded = conn.execute("SELECT count(*),COALESCE(sum(net_pnl_inr),0) FROM trading_audit.paper_trade_ledger").fetchone()
                if recorded != (len(self.exec_mgr.completed_trades), self.exec_mgr.total_realized_pnl):
                    raise ValueError("Paper checkpoint disagrees with ledger. Reconcile before entry.")
        self.forward_reports[sid] = report
        return report["status"] != "SUSPENDED"

    def _sync_closes(self):
        """Persist both classes and check the qualified cohort after a confirmed close."""
        if not self.use_db or not self.exec_mgr:
            return
        trades = list(self.exec_mgr.completed_trades)
        if len(trades) == self._ledger_count:
            return
        from .catalog import database
        with database() as conn:
            for trade in trades[self._ledger_count:]:
                record_close(conn, trade)
        for sid, version in {(t["strategy_id"], t["strategy_version"]) for t in trades[self._ledger_count:]}:
            if sid in self._verified and not self._forward_check(sid, version, self._verified[sid]):
                self.qualified_strategy_ids.discard(sid)
        self._ledger_count = len(trades)

    def _verify_report(self, report, strategy):
        payload = dict(report)
        sha = payload.pop("qualification_sha256", None)
        if (report.get("policy_sha256") != policy_fingerprint() or report.get("assessment_version") != ASSESSMENT_VERSION
                or not sha or sha != json_digest(payload) or report.get("strategy_id") != strategy.strategy_id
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
        self.experimental_reports.pop(sid, None)
        self._persist_strategy_qualification(qualification_report)
        allowed = self._forward_check(sid, strategy.version, qualification_report["qualification_sha256"])
        with self.lock:
            self.qualification_reports[sid] = qualification_report
            if allowed:
                self.qualified_strategy_ids.add(sid)
            else:
                self.qualified_strategy_ids.discard(sid)

    def load_qualifications(self):
        """Verify experimental registration and formal qualification independently."""
        with self.lock:
            self.experimental_reports.clear()
            self._verified.clear()
            self.qualified_strategy_ids.clear()
            self.qualification_reports.clear()
            self.forward_reports.clear()
            self._registry_retry = False
        try:
            rows = self._registry_rows(enroll=True)
            self._sync_closes()
        except Exception:
            self._registry_retry = True
            self.state.errors.append("Qualification registry unavailable. Check local PostgreSQL.")
            return
        archive = None
        for strategy in self.strategies:
            sid = strategy.strategy_id
            row = rows.get((sid, strategy.version))
            if not row:
                continue
            state, params, sha, report = row
            if not isinstance(report, dict):
                self.assessment_status[sid] = "verification_failed"
                continue
            if report.get("holdout_reserved"):
                self.assessment_status[sid] = "interrupted_holdout_locked"
                continue
            if state not in ("candidate", "paper_entry_eligible"):
                self.assessment_status[sid] = "restricted"
                continue
            try:
                if (report or {}).get("kind") == "experimental_registration":
                    if (state != "candidate" or sha is not None or params != strategy.parameters
                            or report != paper_registration(strategy, policy_fingerprint())):
                        raise ValueError("Invalid experimental registration")
                    if archive is None:
                        archive = load_observations(self.var_root / "live")[3:]
                    if archive[1]["rejected_snapshots"]:
                        raise ValueError("Rejected evidence requires review")
                    self.experimental_reports[sid] = report["registration_sha256"]
                    self.assessment_status[sid] = "pending"
                    continue
                if (params != strategy.parameters or not report or sha != report["qualification_sha256"]
                        or state != report["lifecycle_state"] or report["strategy_id"] != sid
                        or report["strategy_version"] != strategy.version or report["parameters"] != params
                        or report["stage_a_eligible"] != (state == "paper_entry_eligible")
                        or sha != json_digest({k: v for k, v in report.items() if k != "qualification_sha256"})):
                    raise ValueError
                if (report.get("policy_sha256") != policy_fingerprint()
                        or report.get("assessment_version") != ASSESSMENT_VERSION
                        or report.get("criteria") != asdict(DEFAULT_CRITERIA)):
                    self.assessment_status[sid] = ("stale_frozen_holdout" if report.get("walk_forward", {}).get("holdout_sessions")
                                                   else "reassessment_required")
                    self.qualification_reports[sid] = report
                    continue
                if state == "candidate":
                    if archive is None:
                        archive = load_observations(self.var_root / "live")[3:]
                    prior = report["evidence"]
                    evidence, coverage = archive
                    if (coverage["rejected_snapshots"] or not set(prior["sessions"]) <= set(evidence["sessions"])
                            or (prior["sessions"] == evidence["sessions"] and prior != evidence)
                            or (prior["sessions"] != evidence["sessions"] and prior["sessions"]
                                and load_observations(self.var_root / "live", prior["sessions"])[3] != prior)
                            or report.get("coverage", {}).get("valid_paired_minutes", 0) > coverage["valid_paired_minutes"]):
                        raise ValueError("Candidate evidence integrity failure")
                if state == "paper_entry_eligible":
                    self._verify_report(report, strategy)
                allowed = state == "paper_entry_eligible" and self._forward_check(sid, strategy.version, sha)
                with self.lock:
                    self.qualification_reports[sid] = report
                    if state == "candidate":
                        self._allow_candidate(strategy, report)
                    if allowed:
                        self.qualified_strategy_ids.add(sid)
                    self.assessment_status[sid] = "completed"
            except Exception:
                self.assessment_status[sid] = "verification_failed"
                self.state.errors.append(f"{sid} failed registry verification. Check version, checksums and FYERS evidence.")

    def qualify(self, strategies, *, changed_only=False):
        """CLI and dashboard share one observed-only qualification and registry writer."""
        with self._research_lock:
            if self._registry_retry:
                self.load_qualifications()
                if self._registry_retry:
                    raise ValueError("Waiting for the qualification registry and paper ledger")
            observations = load_observations(self.var_root / "live")
            results = {}
            rows = self._registry_rows()
            if self.use_db and observations[4].get("rejected_snapshots"):
                self.experimental_reports.clear()
                self.qualified_strategy_ids.clear()
                self._registry_retry = True
                raise ValueError("Rejected paired evidence requires verification before assessment")
            if not self.use_db and observations[0]:
                raise ValueError("Configure PGDATABASE before evaluating a Stage A holdout")
            for strategy in strategies:
                sid = strategy.strategy_id
                existing = rows.get((sid, strategy.version))
                if existing and existing[0] not in ("candidate", "paper_entry_eligible"):
                    self.assessment_status[sid] = "restricted"
                    self.experimental_reports.pop(sid, None)
                    self.qualified_strategy_ids.discard(sid)
                    if changed_only:
                        continue
                    raise ValueError(f"{sid} registry lifecycle is restricted")
                if existing and (existing[1] != strategy.parameters or not isinstance(existing[3], dict)
                                 or self.assessment_status.get(sid) == "verification_failed"):
                    self.experimental_reports.pop(sid, None)
                    self.qualified_strategy_ids.discard(sid)
                    self.assessment_status[sid] = "verification_failed"
                    continue
                prior = (existing[3] or {}) if existing else {}
                if prior.get("holdout_reserved"):
                    self.assessment_status[sid] = "interrupted_holdout_locked"
                    self.experimental_reports.pop(sid, None)
                    self.qualified_strategy_ids.discard(sid)
                    if changed_only:
                        continue
                    raise ValueError(f"{sid} holdout already reserved. Inspect the interrupted assessment.")
                if prior.get("walk_forward", {}).get("holdout_sessions"):
                    if (prior.get("policy_sha256") != policy_fingerprint()
                            or prior.get("assessment_version") != ASSESSMENT_VERSION):
                        self.qualified_strategy_ids.discard(sid)
                        self.assessment_status[sid] = "stale_frozen_holdout"
                        if changed_only:
                            continue
                        raise ValueError(f"{sid} frozen holdout belongs to an older policy or evaluation")
                    # A completed holdout is frozen for this registered version.
                    if (sid not in self.qualification_reports or prior != self.qualification_reports[sid]
                            or existing[2] != prior.get("qualification_sha256")):
                        self.qualified_strategy_ids.discard(sid)
                        self.assessment_status[sid] = "verification_failed"
                        if changed_only:
                            continue
                        raise ValueError(f"{sid} frozen report failed verification")
                    results[sid] = self.qualification_reports[sid]
                    continue
                if (changed_only and prior.get("policy_sha256") == policy_fingerprint()
                        and prior.get("assessment_version") == ASSESSMENT_VERSION
                        and prior.get("evidence") == observations[3] and prior.get("coverage") == observations[4]):
                    continue

                def reserve(days):
                    self.experimental_reports.pop(sid, None)
                    self._reserve_holdout(strategy, observations[3], days)

                self.assessment_status[sid] = "running"
                try:
                    report = assess(strategy, observations, before_holdout=reserve)
                    if report["stage_a_eligible"]:
                        self.register_qualified_strategy(report)
                    else:
                        if self.use_db:
                            self._persist_strategy_qualification(report)
                        with self.lock:
                            self.qualified_strategy_ids.discard(sid)
                            self.qualification_reports[sid] = report
                            self._allow_candidate(strategy, report)
                except Exception as exc:
                    self.assessment_status[sid] = "experiment_error"
                    self.state.errors.append(f"{sid} Stage A failed ({type(exc).__name__}). Inspect reservation and storage.")
                    self._registry_retry = True
                    raise
                self.assessment_time[sid, strategy.version] = datetime.now(timezone.utc).isoformat()
                self.assessment_status[sid] = "completed"
                results[sid] = report
            return results

    def finalize_closing_assessment(self, day):
        """Append a stable registry snapshot to the matching financial report."""
        with self._research_lock:
            self._write_closing_assessment(day)

    def _write_closing_assessment(self, day):
        from psycopg.types.json import Jsonb
        from .catalog import database
        report = self.state.daily_reports.get(day, {})
        if report.get("assessment_delivery") != "pending":
            return
        body = dict(version=1, session=day, report_sha256=report["report_sha256"],
                    assessments={s.strategy_id: dict(version=s.version,
                                 status=self.assessment_status.get(s.strategy_id, "pending"),
                                 stage_a=self.qualification_reports.get(s.strategy_id, {}).get("status"),
                                 evidence=self.qualification_reports.get(s.strategy_id, {}).get("evidence"),
                                 assessed_at=self.assessment_time.get((s.strategy_id, s.version)),
                                 qualification_sha256=self.qualification_reports.get(s.strategy_id, {}).get("qualification_sha256"))
                                 for s in self.strategies})
        with database() as conn:
            saved = conn.execute("""INSERT INTO trading_audit.closing_assessment(report_sha256, payload)
                                 VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING payload""",
                                 (body["report_sha256"], Jsonb(body))).fetchone()
            if not saved:
                body, = conn.execute("SELECT payload FROM trading_audit.closing_assessment WHERE report_sha256=%s",
                                     (body["report_sha256"],)).fetchone()
        dest = self.var_root / f"closing_assessment_{day}_{body['report_sha256']}.json"
        temp = dest.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(**body, assessment_sha256=json_digest(body))), encoding="utf-8")
        temp.replace(dest)
        self.closing_assessments[day] = body
        if self.on_closing_assessment and saved:
            self.on_closing_assessment(body)

    def _archive_previous(self, conn, sid, version):
        """Keep the prior signed assessment before the registry replaces a candidate."""
        row = conn.execute("""SELECT qualification_sha256, qualification_report, updated_at
                              FROM trading_audit.strategy_registry
                              WHERE strategy_id=%s AND strategy_version=%s FOR UPDATE""", (sid, version)).fetchone()
        if not row or not row[1] or row[1].get("holdout_reserved"):
            return
        sha, report, stamp = row
        if sha is None and report.get("kind") == "experimental_registration":
            body = {k: v for k, v in report.items() if k != "registration_sha256"}
            if report.get("registration_sha256") != json_digest(body):
                raise ValueError("Cannot supersede damaged experimental registration")
            return
        if not sha or sha != report.get("qualification_sha256") or sha != json_digest(
                {k: v for k, v in report.items() if k != "qualification_sha256"}):
            raise ValueError("Cannot supersede a damaged qualification record")
        folder = self.var_root / "qualification_history"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / (sha + ".json")
        if dest.exists():
            if json.loads(dest.read_bytes())["report"] != report:
                raise ValueError("Conflicting qualification history")
            return
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(assessed_at=stamp.isoformat(), report=report)), encoding="utf-8")
        tmp.replace(dest)

    def _reserve_holdout(self, strategy, evidence, days):
        """Commit before reading holdout results. Interrupted attempts remain locked to this version."""
        from psycopg.types.json import Jsonb
        from .catalog import database
        reservation = dict(holdout_reserved=True, evidence=evidence, sessions=days, policy_sha256=policy_fingerprint())
        with database() as conn:
            self._archive_previous(conn, strategy.strategy_id, strategy.version)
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
                self._archive_previous(conn, report["strategy_id"], report["strategy_version"])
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
                         AND strategy_registry.parameters=EXCLUDED.parameters
                         AND strategy_registry.qualification_report #> '{walk_forward,holdout_sessions}' IS NULL
                         AND (NOT COALESCE(strategy_registry.qualification_report ? 'holdout_reserved',false)
                              OR (strategy_registry.qualification_report->'policy_sha256'=EXCLUDED.qualification_report->'policy_sha256'
                                  AND strategy_registry.qualification_report->'evidence'=EXCLUDED.qualification_report->'evidence'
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
                with conn.cursor() as cursor:
                    cursor.executemany("""INSERT INTO trading_audit.decision_audit
                       (decision_sha256, as_of_utc, mode, decision, payload)
                       VALUES (%s, %s, %s, %s, %s) ON CONFLICT (decision_sha256) DO NOTHING""",
                       [(d["decision_sha256"], datetime.fromisoformat(d["as_of_utc"]), d["mode"], d["decision"], Jsonb(d))
                        for d in [*self._audit_pending, audit_entry]])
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
            self._audit_pending.clear()
        except Exception as exc:
            self.invalidate_preflight("audit_sync_failed", clear_mapping=False,
                                      at=datetime.fromisoformat(audit_entry["as_of_utc"]))
            if not self._audit_pending:
                self.state.errors.append(f"Audit DB sync failed ({type(exc).__name__}). Local decisions pending retry.")
            self._audit_pending.append(audit_entry)

    def save_state(self) -> None:
        if self._checkpoint_invalid:
            return  # Retain the unreadable checkpoint for operator recovery.
        self.var_root.mkdir(parents=True, exist_ok=True)
        mgr = self.exec_mgr
        risk = None if not mgr else {
            "session_day": mgr.session_day,
            "completed_today": mgr.completed_today,
            "daily_stop": mgr.daily_stop,
            "intervention_required": mgr.intervention_required,
            "intervention_reasons": sorted(mgr.intervention_reasons),
            "realized_pnl_today": str(mgr.realized_pnl_today),
            "total_realized_pnl": str(mgr.total_realized_pnl),
            "completed_trades": mgr.completed_trades,
        }
        payload = {
            "state": self.state.to_dict(),
            "policy_sha256": policy_fingerprint(),
            "operational_events": self.state.operational_events,
            "provider_health": self.state.provider_health,
            "research_portfolios": self.research_portfolios,
            "research_pending": self._research_pending,
            "last_account": mgr.last_account if mgr else getattr(self, "_saved_account", {}),
            "external_reviews": mgr.external_reviews if mgr else getattr(self, "_saved_reviews", {}),
            "risk": risk if mgr else getattr(self, "_saved_risk", None),
            "decisions": self.state.decision_log,
            "audit_pending": self._audit_pending,
            "last_entry_minute": self.last_entry_minute,
            "last_poll_minute": self.last_poll_minute.isoformat() if self.last_poll_minute else None,
            "entry_intent": self.entry_intent,
            "paper_receipts": mgr.submitted_intents if mgr else getattr(self, "_saved_receipts", {}),
            "tracked_position": ({k: str(v) if isinstance(v, Decimal) else v
                                  for k, v in asdict(mgr.active_position).items()}
                                 if mgr and isinstance(mgr.active_position, TrackedPosition) else self._saved_position if not mgr else None),
            "pending_order": self._pending_order,
            "open_position": (self.exec_mgr.active_position.option_symbol if mgr and mgr.active_position
                              else (self._saved_position or {}).get("option_symbol") if not mgr else None),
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
            self._checkpoint_invalid = prior.get("checkpoint_invalid", False)
            state = prior["state"]
            self.state.operational_events = prior.get("operational_events", [])
            self.state.provider_health = prior.get("provider_health", {})
            self.research_portfolios = prior.get("research_portfolios", {})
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
                    if self.exec_mgr and report.get("report_status") == "PROVISIONAL_RECONCILIATION_INCOMPLETE":
                        self._next_eod_retry = datetime.now(timezone.utc)
            self.state.decision_log = prior.get("decisions", [])
            self._audit_pending = prior.get("audit_pending", [])
            self.last_entry_minute = prior.get("last_entry_minute")
            if prior.get("last_poll_minute"):
                self.last_poll_minute = datetime.fromisoformat(prior["last_poll_minute"])
            self._pending_order = bool(prior.get("pending_order"))
            self._saved_reviews = prior.get("external_reviews", {})
            self._saved_account = prior.get("last_account", {})
            if self.exec_mgr:
                self.exec_mgr.last_account = self._saved_account.copy()
                self.exec_mgr.external_reviews = self._saved_reviews.copy()
                self.exec_mgr.uncertain = bool(prior.get("uncertain"))
            self.entry_intent = prior.get("entry_intent")
            self._saved_receipts = prior.get("paper_receipts", {})
            if self.exec_mgr:
                self.exec_mgr.submitted_intents = dict(self._saved_receipts)
            position = prior.get("tracked_position")
            self._saved_position = position.copy() if position else None
            if position and self.exec_mgr:
                saved_auth = position.get("authorization")
                if saved_auth and (not self.entry_intent or self.entry_intent.get("intent_id") != position["intent_id"]
                                   or self.entry_intent.get("authorization") != saved_auth
                                   or position["stage_a_sha256"] != saved_auth["stage_a_sha256"]
                                   or saved_auth["contract"]["symbol"] != position["option_symbol"]
                                   or saved_auth["contract"]["instrument_token"] != position["instrument_token"]):
                    raise ValueError("Conflicting paper checkpoint")
                for k in ("entry_price", "stop_price", "target_price", "planned_loss_inr", "entry_costs_inr", "exit_price"):
                    if position.get(k) is not None:
                        position[k] = Decimal(position[k])
                self.exec_mgr.active_position = TrackedPosition(**position)
            self._saved_risk = prior.get("risk")
            if self._saved_risk and self.exec_mgr:
                for key in ("session_day", "completed_today", "daily_stop", "intervention_required", "completed_trades"):
                    setattr(self.exec_mgr, key, self._saved_risk[key])
                self.exec_mgr.intervention_reasons = set(self._saved_risk.get("intervention_reasons", []))
                for key in ("realized_pnl_today", "total_realized_pnl"):
                    setattr(self.exec_mgr, key, Decimal(self._saved_risk[key]))
            if position or prior.get("open_position") or prior.get("uncertain") or prior.get("pending_order"):
                self.state.crash_uncertain = True
                self.state.errors.append("Uncertain prior shutdown. Reconcile paper account before resuming.")
        except (KeyError, TypeError, ValueError, OSError, ArithmeticError):
            self.state.crash_uncertain = True
            self._checkpoint_invalid = True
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
                details = {k: info[k] for k in ("attempts", "category", "operation", "http_status", "code")
                           if info.get(k) is not None}
                self.state.provider_health[provider] = dict(connected=connected, checked_utc=at, down_since=since,
                                                          status=info.get("status"), **details)
                retried = connected and info.get("attempts", 1) > 1
                if prev and connected == prev["connected"] and not retried:
                    continue
                kind = "outage"
                if connected:
                    kind = "baseline" if prev is None else "recovery"
                if retried and (not prev or prev["connected"]):
                    kind = "retry_recovered"
                event = dict(kind=kind, provider=provider, at_utc=at, status=info.get("status"), mode=self.state.mode,
                             session=stamp.astimezone(IST).date().isoformat(), **details)
                if kind == "recovery":
                    event["downtime_seconds"] = (stamp - datetime.fromisoformat(prev["down_since"])).total_seconds()
                changes.append(event)
            if changes:
                self.state.operational_events.extend(changes)
                self.save_state()
        return changes

    def clear_crash_and_intervention(self, *, operator_note: str = "operator_verified") -> dict:
        mgr = self.exec_mgr
        if self._checkpoint_invalid:
            raise ValueError("Saved checkpoint failed verification. Restore a verified backup before clearing.")
        if not mgr:
            raise ValueError("MegaBull account reads required before clearing safety controls")
        if self._pending_order or (self.entry_intent and not mgr.active_position and
                mgr.submitted_intents.get(self.entry_intent["intent_id"], {}).get("status") in (None, "SUBMISSION_UNCERTAIN")):
            raise ValueError("Entry acknowledgement unresolved. Match the reserved intent to a broker receipt.")
        if mgr.active_position and mgr.active_position.status == "EXIT_UNCERTAIN":
            raise ValueError("Exit acknowledgement missing. Verify the sell receipt before clearing.")
        account = mgr.client.get_orders(), mgr.client.get_positions()
        probe = PaperExecutionManager(mgr.client)
        probe.reconcile(account_reads=account)
        if probe.last_account["outstanding_ids"] or any(p["qty"] for p in probe.last_account["positions"]):
            raise ValueError("MegaBull has outstanding orders or exposure. Inspect quantities before clearance.")
        known_ids = {i for t in mgr.completed_trades for i in (t["entry_order_id"], t["exit_order_id"])}
        for prior in mgr.external_reviews.values():
            known_ids.update(prior["order_ids"])
        unexpected = sorted(set(probe.last_account["unattributed_order_ids"]) - known_ids)
        probe.last_account["unattributed_order_ids"] = unexpected
        if mgr.active_position and mgr.active_position.status == "PENDING_EXIT":
            own_exit = mgr.active_position.exit_order_id
            if not set(unexpected) - {mgr.active_position.entry_order_id, own_exit}:
                mgr.reconcile(account_reads=account)
                self._sync_closes()
                self.save_state()
                if mgr.active_position:
                    raise ValueError("Pending sell still requires terminal execution evidence")
                unexpected = []
        if mgr.active_position or unexpected:
            from .account_review import archived_flat_account, flat_session_review
            day = datetime.now(IST).date().isoformat()
            pos = mgr.active_position
            if pos and (not self.entry_intent or self.entry_intent["intent_id"] != pos.intent_id):
                raise ValueError("Tracked position lacks its persistent entry intent")
            if pos:
                entry_day = datetime.fromisoformat(pos.opened_at_utc).astimezone(IST).date().isoformat()
                if day != entry_day:
                    if probe.last_account["unattributed_order_ids"]:
                        raise ValueError("Review current-session executions before previous-day recovery")
                    day = entry_day
                    account = archived_flat_account(self.var_root / "incident_evidence", day, pos.entry_order_id,
                                                    mgr.client.day_report(day))
            review = flat_session_review(*account, mgr.completed_trades, pos, day)
            if review["non_strategy_order_ids"] or pos:
                review = self._journal_account_review(mgr, pos, review)
                self._apply_flat_account_review(mgr, pos, day, review)
        probe.last_account["reviewed_order_ids"] = unexpected
        probe.last_account["unattributed_order_ids"] = []
        mgr.uncertain = False
        mgr.last_reconciled_utc = probe.last_account["checked_utc"]
        mgr.last_account = probe.last_account
        self.invalidate_preflight("operator_clearance", clear_mapping=False)
        self.state.crash_uncertain = False
        self.state.emergency_stop = False
        self.state.paused = True
        self.state.errors.append("Operator verified flat account. Entries paused.")
        try:
            self.save_state()
        except OSError:
            self.state.crash_uncertain = True
            self.state.emergency_stop = True
            raise ValueError("Recovery journal committed or checkpoint unavailable. Verify storage and retry.") from None
        return self.state.to_dict()

    def _journal_account_review(self, mgr, pos, review):
        from .catalog import database
        from psycopg.types.json import Jsonb
        if not self.use_db:
            raise ValueError("PostgreSQL is required to journal external interventions")
        # Normalize provider Decimals before hashing and JSONB serialization.
        review = json.loads(json.dumps(review, default=str))
        sha = json_digest(review)
        if self.state_file.is_file():
            checkpoint = self.state_file.read_bytes()
            folder = self.var_root / "incident_evidence" / "checkpoints"
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / (digest(checkpoint) + ".json")
            if not dest.exists():
                dest.write_bytes(checkpoint)
            if dest.read_bytes() != checkpoint:
                raise ValueError("Could not preserve the pre-recovery checkpoint")
        with database() as conn:
            stats = conn.execute("SELECT count(*), COALESCE(sum(net_pnl_inr),0) FROM trading_audit.paper_trade_ledger").fetchone()
            if stats != (len(mgr.completed_trades), mgr.total_realized_pnl):
                raise ValueError("Reconcile the strategy ledger and checkpoint before external recovery")
            if pos:
                proof = conn.execute("SELECT entry_proof FROM trading_audit.paper_entry_intent WHERE intent_id=%s",
                                     (pos.intent_id,)).fetchone()
                if not proof or proof[0] != pos.authorization:
                    raise ValueError("Stored entry authorization disagrees with tracked position")
            conn.execute("""INSERT INTO trading_audit.decision_audit
                (decision_sha256,as_of_utc,mode,decision,payload)
                VALUES (%s,clock_timestamp(),'paper','EXTERNAL_ACCOUNT_REVIEW',%s)
                ON CONFLICT (decision_sha256) DO NOTHING""", (sha, Jsonb(review)))
        return review

    @staticmethod
    def _apply_flat_account_review(mgr, pos, day, review):
        mgr.external_reviews[day] = review
        mgr.active_position = None
        mgr._roll_session_if_needed(datetime.now(IST))
        if mgr.session_day == day:
            mgr.completed_today = max(mgr.completed_today, review["buys"])
        limits = mgr.risk_limits()
        mgr.daily_stop |= limits["daily"] <= 0
        if limits["drawdown"] <= 0:
            mgr.intervention_reasons.add("drawdown")
        # Older checkpoints stored one flag for short exposure, overnight exposure and drawdown.
        # Establish its origin from verified history before clearing a legacy flag.
        if mgr.intervention_required and not mgr.intervention_reasons:
            balance = Decimal(0)
            for trade in mgr.completed_trades:
                balance += Decimal(trade["net_pnl_inr"])
                if balance <= -APPROVED_POLICY.baseline_drawdown_limit_inr:
                    mgr.intervention_reasons.add("drawdown")
            if not review["observed_short"] and not (pos and mgr.session_day != day):
                mgr.intervention_reasons.add("unclassified_intervention")
        mgr.intervention_reasons.difference_update(("external_short", "overnight_position"))
        mgr.intervention_required = bool(mgr.intervention_reasons)

    def pause(self) -> None:
        self.state.paused = True
        self.save_state()

    def resume(self) -> None:
        if self.exec_mgr and (self.exec_mgr.uncertain or self.exec_mgr.intervention_required or self.exec_mgr.daily_stop):
            raise ValueError("Execution or risk restriction active. Inspect broker reconciliation and risk limits.")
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
                    self.save_state()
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

    def invalidate_preflight(self, reason="explicit_recheck", *, clear_mapping=True, at=None):
        """A failed health probe revokes readiness, not the verified session master."""
        self.state.pre_market_passed = False
        self._preflight_trigger = reason
        self._preflight_fyers = None
        self.state.pre_market_blockers = [f"Pre-market verification required ({reason})."]
        self.state.pre_market_checks = dict(status="recheck_required", trigger=reason)
        self._prepared_mode = None
        if clear_mapping:
            self.instrument_tokens = {}
            self._mapping_error = None
            self._mapping_retry_at = None
        if self._paper_read is not None:
            self._paper_read.cancel()
            self._paper_read = None
        stamp = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.state.operational_events.append(dict(kind="preflight_invalidated", at_utc=stamp.isoformat(),
                                                  session=stamp.astimezone(IST).date().isoformat(),
                                                  mode=self.state.mode, reason=reason, mapping_cleared=clear_mapping))

    def resume_preflight(self, future, at=None):
        """Apply a completed worker during idle time without taking another quote or polling a tick."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self.lock:
            phase = market_phase(now)
            if (future not in (self._master_read, self._paper_read) or not future.done()
                    or self._prepared_mode != self.state.mode or self.state.active_session != phase["session"]
                    or phase["phase"] not in ("pre_market", "open", "late_session")
                    or (self.exec_mgr and self.exec_mgr.active_position) or not self._preflight_fyers
                    or now.replace(second=0, microsecond=0) != self._preflight_fyers[0]):
                return False
            self.run_pre_market(now, background=True, _resume=True)
            self.state.last_phase = phase["phase"]
            return True

    def _check_master(self, now, phase, checks, blockers, pending, background):
        master_error = None
        if self.fyers and self.fyers._managed and phase["is_trading_day"] and not self.contracts:
            today = now.astimezone(IST).date()
            try:
                if self._master_read is None or self._master_day != today:
                    self._master_day = today
                    self._master_started = now
                    self._master_read = self._master_worker.submit(session_contracts, self.var_root / "contracts", today)
                if not background or self._master_read.done():
                    if self._master_day == today:
                        verified = self._master_read.result()
                        if not verified:
                            raise ValueError("Empty master")
                        self.contracts = verified
                    self._master_read = None
            except Exception as exc:
                self._master_read = None
                master_error = (f"FYERS contract master verification failed for {phase['session']} IST "
                                f"({type(exc).__name__}). Check public download and archive access. Retrying next cycle.")
        checks["master"] = ("verified" if self.contracts else "failed" if master_error else
                            "checking" if self._master_read else "unavailable")
        checks["master_contracts"] = len(self.contracts)
        if self.contracts:
            checks["master_sha256"] = next(iter(self.contracts.values())).get("master_sha256")
        if master_error:
            blockers.append(master_error)
        elif self._master_read and now - self._master_started >= timedelta(minutes=2):
            checks["master"] = "overdue"
            blockers.append("FYERS master read overdue. Check public download and local archive access.")
        elif self._master_read:
            pending.append(f"Checking FYERS contract master for {phase['session']} IST. Verified books need this file.")

    def _check_paper(self, now, phase, conn, checks, blockers, pending, background):
        broker = self.exec_mgr.client if self.exec_mgr else None
        reconcile_info = None
        checks.update(account="deferred", reconciliation="deferred", mapping="deferred")
        if not broker:
            checks["account"] = "missing_credentials"
            blockers.append(conn["megabull"]["error"])
        elif not self.contracts or not conn["ready_for_shadow"] or not phase["is_trading_day"]:
            if self._paper_read:
                self._paper_read.cancel()
                self._paper_read = None
            conn["megabull"] = dict(configured=True, connected=None, status="deferred", error=None)
            if not self.contracts and checks["master"] == "unavailable":
                blockers.append(f"No verified FYERS contracts for {phase['session']} IST. Check master access.")
        else:
            reconcile_info = self._check_account(now, phase, broker, conn, checks, blockers, pending, background)
        if self._mapping_error:
            checks["mapping"] = "retry_scheduled" if self._mapping_retry_at else "failed"
            blockers.append(self._mapping_error)
            if self._mapping_retry_at:
                checks["mapping_retry_utc"] = self._mapping_retry_at.isoformat()
        elif self.instrument_tokens:
            checks["mapping"] = "verified"
            checks["mapping_sha256"] = json_digest(self.instrument_tokens)
        checks["mapped_contracts"] = len(self.instrument_tokens)
        return reconcile_info

    def _check_account(self, now, phase, broker, conn, checks, blockers, pending, background):
        reconcile_info = None
        if (self._paper_read and self._paper_read.done()
                and now - self._paper_progress["started"] >= timedelta(minutes=2)):
            self._paper_read = None
            self.state.errors.append("Discarded overdue MegaBull account snapshot. Checking current orders and positions.")
        if self._mapping_retry_at and now >= self._mapping_retry_at:
            self._mapping_retry_at = self._mapping_error = None
        if self._paper_read is None:
            contracts = None
            if not self.instrument_tokens and not self._mapping_error:
                contracts = {ticker: spec for ticker, spec in self.contracts.items()
                             if spec["expiry"] >= phase["session"]}
            self._paper_progress = {"current": ("orders", 1), "started": now}
            self._paper_read = self._paper_worker.submit(
                _read_paper_preflight, broker, contracts, self._paper_progress)
        if background and not self._paper_read.done():
            message = self._paper_pending_message(checks)
            if now - self._paper_progress["started"] >= timedelta(minutes=2):
                blockers.append(f"Overdue check. {message} Inspect provider connectivity before rechecking.")
            else:
                pending.append(message)
            conn["megabull"] = dict(configured=True, connected=None, status="checking", error=None)
        else:
            future = self._paper_read
            self._paper_read = None
            health, account, tokens, mapping_error, retryable = future.result()
            conn["megabull"] = health
            checks["account"] = health["status"]
            checks["account_attempts"] = health.get("attempts", 1)
            if not health["connected"]:
                checks.update({k: health[k] for k in ("operation", "http_status", "category") if health.get(k)})
                blockers.append(health["error"])
            else:
                checks["reconciliation"] = "failed"
                try:
                    reconcile_info = self.exec_mgr.reconcile(now, account_reads=account)
                    if reconcile_info["reconciled"]:
                        checks["reconciliation"] = "verified"
                        checks["account_evidence_sha256"] = reconcile_info["evidence_sha256"]
                    else:
                        self.state.crash_uncertain = True
                        blockers.append("MegaBull account has unresolved orders, positions or uncertainty.")
                except MegaBullExecutionError as exc:
                    blockers.append(str(exc))
                except Exception:
                    blockers.append("MegaBull reconciliation failed. Verify today's orders and positions.")
                if tokens:
                    self.instrument_tokens = tokens
                elif mapping_error:
                    self._mapping_error = mapping_error
                    if retryable:
                        self._mapping_retry_at = now + timedelta(minutes=2)
                elif not self.instrument_tokens and not self._mapping_error:
                    blockers.append("No verified MegaBull option tokens. Recheck both instrument masters.")
        return reconcile_info

    def _paper_pending_message(self, checks):
        operation, attempt = self._paper_progress["current"]
        checks.update(account="read" if operation == "instruments" else "checking",
                      operation=operation, attempt=attempt)
        if operation == "instruments":
            checks["mapping"] = "checking"
            return "Verifying MegaBull CSV identities and tokens against the FYERS master."
        return f"Reading MegaBull {operation} (attempt {attempt}) for account reconciliation."

    def preflight_snapshot(self):
        """Refresh the displayed worker step without authorizing or consuming results."""
        with self.lock:
            checks = self.state.pre_market_checks.copy()
            blockers = self.state.pre_market_blockers.copy()
            if self._paper_read and checks.get("status") == "checking":
                if self._paper_read.done():
                    blockers = ["MegaBull reads returned. The session controller must validate the result."]
                else:
                    blockers = [self._paper_pending_message(checks)]
            return checks, blockers

    def run_pre_market(self, at: datetime | None = None, *, background=False, _resume=False) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        phase = market_phase(now)
        crash_flagged = self.detect_uncertain_restart()
        if self.state.active_session and self.state.active_session != phase["session"]:
            self._roll_session(phase["session"], now)
        self.state.pre_market_passed = False
        disk = disk_health(self.var_root)
        paper = self.state.mode == "paper"
        if _resume:
            conn = dict(self._preflight_fyers[1])
        else:
            conn = check_connectivity(self.fyers, now=now)
            self._preflight_fyers = (now.replace(second=0, microsecond=0), dict(conn))

        reconcile_info = None
        blockers = []
        pending = []
        checks = dict(trigger=self._preflight_trigger, session=phase["session"], fyers_quote=conn["fyers"]["status"],
                      account="not_required", reconciliation="not_required", mapping="not_required")
        if not phase["is_trading_day"]:
            blockers.append("Outside a scheduled trading session.")
        if not disk["healthy"]:
            blockers.append("Insufficient disk space for session evidence.")
        if self.state.mode != "offline" and not conn["ready_for_shadow"]:
            blockers.append(conn["fyers"]["error"])
        self._check_master(now, phase, checks, blockers, pending, background)
        if paper:
            reconcile_info = self._check_paper(now, phase, conn, checks, blockers, pending, background)
        else:
            conn["megabull"] = dict(configured=bool(self.exec_mgr), connected=None, status="not_required", error=None)
        if self.state.crash_uncertain:
            blockers.append("Reconcile the paper account and clear the uncertainty latch.")
        if self.state.emergency_stop:
            blockers.append("Emergency stop is active.")
        for message in blockers:
            if message not in self.state.pre_market_blockers:
                self.state.errors.append(f"{now.isoformat()} [{self.state.mode}] {message}")
        checks["status"] = "blocked" if blockers else "checking" if pending else "passed"
        blockers.extend(pending)
        ready = not blockers
        # A probe can be healthy before reconciliation or mapping has passed.
        conn["ready_for_paper"] = paper and ready
        if (self.state.pre_market_blockers != blockers
                or self.state.pre_market_checks.get("status") != checks["status"]):
            self.state.operational_events.append(dict(kind="preflight", at_utc=now.isoformat(),
                                                      mode=self.state.mode, checks=checks.copy(), blockers=blockers.copy()))
        self.state.pre_market_checks = dict(**checks, checked_utc=now.isoformat())
        self.state.pre_market_blockers = blockers
        self.state.active_session = phase["session"]
        self.state.pre_market_passed = ready
        self._prepared_mode = self.state.mode
        self.state.last_phase = phase["phase"] if background else "pre_market"
        self.state.last_heartbeat_utc = now.isoformat()
        self.save_state()
        return {
            "phase": "pre_market",
            "ready": ready,
            "checks": self.state.pre_market_checks.copy(),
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
                "limits": self.exec_mgr.risk_limits(),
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
            if self._audit_pending:
                block_reasons.append("audit_database_sync_pending")
            if self._registry_retry:
                block_reasons.append("registry_recovery_pending")
            if self.use_db and self.exec_mgr and self._ledger_count != len(self.exec_mgr.completed_trades):
                try:
                    self._sync_closes()
                except Exception:
                    block_reasons.append("paper_ledger_sync_pending")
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
            if realtime and self.fyers and self.fyers._managed and not (observation_attempt or {}).get("paired_sha256"):
                block_reasons.append("synchronized_receipt_required")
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
            candidate_pool = [s for s in self.strategies if s.strategy_id in self.paper_strategy_ids]
            if not candidate_pool:
                block_reasons.append("no_verified_paper_strategies")
        else:
            candidate_pool = self.strategies

        sampled_chains = self.premium_history.observe(now, self.latest_option_chains)
        execution_chains = sampled_chains
        mapping_rejections = []
        if self.state.mode == "paper" and not block_reasons:
            execution_chains = {}
            for name, chain in sampled_chains.items():
                verified = []
                for quote in chain["contracts"]:
                    symbol = quote["symbol"]
                    spec = self.contracts.get(symbol)
                    token = self.instrument_tokens.get(symbol)
                    if spec and token and quote.get("instrument_token") == token and all(
                            quote.get(k) == value for k, value in spec.items()):
                        verified.append(quote)
                    else:
                        mapping_rejections.append(dict(symbol=symbol, reason="unverified_execution_mapping"))
                execution_chains[name] = dict(chain, contracts=verified)
        eligible_strats = [] if block_reasons else candidate_pool
        opp = score_opportunities(
            as_of=now,
            intel=intel,
            strategies=eligible_strats,
            option_chains=execution_chains,
            portfolio_state=portfolio_state,
        )
        if mapping_rejections:
            opp.setdefault("rejected_alternatives", []).extend(mapping_rejections)
        if not block_reasons and self.state.mode == "paper" and opp["decision"] == "TRADE CANDIDATE":
            sel = opp["selected_opportunity"]
            sid = sel["strategy_id"]
            try:
                row = self._registry_rows()[(sid, sel["strategy_version"])]
                qualified = sid in self.qualified_strategy_ids
                expected_state = "paper_entry_eligible" if qualified else "candidate"
                expected_digest = (self._verified if qualified else self.experimental_reports)[sid]
                registration = row[3].get("kind") == "experimental_registration"
                stored_digest = row[3].get("registration_sha256") if registration else row[2]
                trusted = (paper_registration(next(s for s in eligible_strats if s.strategy_id == sid), policy_fingerprint())
                           if registration and not qualified and row[2] is None else self.qualification_reports.get(sid))
                if (row[0] != expected_state or stored_digest != expected_digest
                        or row[3].get("policy_sha256") != policy_fingerprint()
                        or row[3] != trusted or row[1] != row[3]["parameters"]
                        or not any(s.strategy_id == sid and s.version == sel["strategy_version"]
                                   and s.parameters == row[1] for s in eligible_strats)):
                    raise ValueError
                if not self._forward_check(sid, sel["strategy_version"], expected_digest if qualified else None):
                    block_reasons.append("stage_b_suspended")
                    self.qualified_strategy_ids.discard(sid)
            except Exception:
                self.experimental_reports.pop(sid, None)
                block_reasons.append("strategy_registry_reverification_failed")
                self._registry_retry = True
                self.qualified_strategy_ids.discard(sid)
            if not block_reasons:
                try:
                    if not self.exec_mgr.reconcile(now)["reconciled"] or self.state.crash_uncertain:
                        raise ValueError
                except Exception:
                    self.invalidate_preflight("entry_reconciliation_failed", clear_mapping=False, at=now)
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
            authorization = dict(execution_class="qualified_paper" if qualified else "experimental_paper",
                                 stage_a_sha256=expected_digest if qualified else None,
                                 paired_sha256=(observation_attempt or {}).get("paired_sha256"),
                                 registry_sha256=expected_digest, policy_sha256=policy_fingerprint(),
                                 variant="dual_view" if sel.get("confirmation") else "baseline",
                                 contract=dict(spec, symbol=sel["option_symbol"], instrument_token=token),
                                 strategy_id=sid, strategy_version=sel["strategy_version"],
                                 decision_utc=now.isoformat(), decision_sha256=opp.get("decision_sha256"),
                                 planned_loss_inr=sel.get("planned_loss_inr"),
                                 observed_quote=dict(bid=sel.get("bid"), ask=sel.get("entry_ask"),
                                                     ask_qty=sel.get("ask_qty")),
                                 rationale=sel.get("rationale"), confirmation=sel.get("confirmation"))
            opp["authorization"] = authorization
            self.entry_intent = dict(intent_id=intent, authorization=authorization)
            self._pending_order = True
            self.save_state()
            submitting = False
            try:
                with self._entry_registry_guard(sid, sel["strategy_version"], row, intent, authorization):
                    if realtime and datetime.now(timezone.utc).replace(second=0, microsecond=0) != now.replace(second=0, microsecond=0):
                        raise ValueError("Decision minute elapsed")
                    submitting = True
                    exec_receipt = self.exec_mgr.submit_entry(opp, intent_id=intent, at=now)
                    if exec_receipt["status"] in ("BLOCKED", "SKIPPED"):
                        self.exec_mgr.submitted_intents[intent] = dict(exec_receipt, intent_id=intent)
            except Exception:
                if submitting:
                    self.exec_mgr.uncertain = True
                    self.state.crash_uncertain = True
                    self.state.execution_failures += 1
                    exec_receipt = {"status": "UNCERTAIN", "intent_id": intent}
                else:
                    self._registry_retry = True
                    opp["blockers"].append("final_authorization_unavailable")
                    opp["decision"] = "NO TRADE"
                    exec_receipt = {"status": "BLOCKED", "intent_id": intent}
            self._pending_order = False
        elif self.state.mode == "shadow" and opp["decision"] == "TRADE CANDIDATE":
            exec_receipt = {"status": "SHADOW_ONLY_NO_ORDER", "note": "Stage 3 shadow mode blocks order submission"}

        audit_entry = {
            "policy_sha256": policy_fingerprint(),
            "as_of_utc": now.isoformat(),
            "mode": self.state.mode,
            "execution_class": ((opp.get("authorization") or {}).get("execution_class")
                                if self.state.mode == "paper" else "shadow_research" if self.state.mode == "shadow" else None),
            "decision": opp["decision"],
            "signals_considered": opp.get("signals_considered", []),
            "rejected_alternatives": opp.get("rejected_alternatives", []),
            "blockers": opp["blockers"],
            "selected_opportunity": opp["selected_opportunity"],
            "execution": exec_receipt,
            "confirmations": opp.get("confirmations", []),
            "exit_action": exit_action,
        }
        if opp.get("authorization"):
            audit_entry["entry_intent"] = self.entry_intent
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
                                                    sampled_chains if current_bars else {}, self._research_pending,
                                                    self.research_portfolios)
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
                self.state.errors.append("Tick notification failed. Decision retained in the audit log.")
        if self.on_risk_event is not None:
            try:
                self.on_risk_event(self.state.to_dict(), self.exec_mgr)
            except Exception:
                self.state.errors.append("Risk notification failed. Verify the local position and risk status.")
        return audit_entry

    def monitor_position(self, now):
        """Risk processing runs before history, even with failed checks or paused entries."""
        mgr = self.exec_mgr
        if not mgr:
            return None
        if not mgr.active_position:
            if self.state.emergency_stop or self.state.crash_uncertain:
                try:
                    return mgr.reconcile(now)
                except (MegaBullExecutionError, OSError) as exc:
                    self.state.errors.append(f"Broker reconciliation unavailable ({type(exc).__name__}).")
                    return {"action": "operator_reconciliation_required"}
            return None
        if self.state.mode != "paper":
            try:
                return mgr.reconcile(now)
            except (MegaBullExecutionError, OSError) as exc:
                self.state.crash_uncertain = True
                self.state.errors.append(f"Broker reconciliation required in Shadow ({type(exc).__name__}).")
                return {"action": "operator_reconciliation_required"}
            finally:
                self.save_state()
        pos = mgr.active_position
        mandatory = market_phase(now)["square_off_required"]
        bid = None
        self.position_mark = None
        if not mandatory and self.fyers and self.fyers.has_credentials:
            try:
                with self.fyers.lock:
                    depth = self.fyers.get_depth(pos.option_symbol)
                bid = depth["bid"]
                received = datetime.fromisoformat(depth["observed_at_utc"])
                if (not bid or not 0 < float(bid) < float("inf") or depth["symbol"] != pos.option_symbol
                        or received.replace(second=0, microsecond=0) != now.replace(second=0, microsecond=0)
                        or type(depth["bid_qty"]) is not int or depth["bid_qty"] < pos.units):
                    raise ValueError
                self.position_mark = dict(symbol=pos.option_symbol, received=received.isoformat(), bid=str(bid))
            except Exception:
                bid = None
                self.state.errors.append("Position bid unavailable. Verify paper risk immediately.")
        try:
            if pos.status == "OPEN" and not mandatory and bid is None:
                mgr.reconcile(now)
            if mandatory and pos.status == "PENDING_ENTRY":
                mgr.reconcile(now)
                if mgr.active_position is pos and pos.status == "PENDING_ENTRY":
                    if not getattr(pos, "cancel_requested", False):
                        pos.cancel_requested = True
                        self.save_state()
                        mgr.client.cancel_orders([pos.entry_order_id])
                    return {"action": "awaiting_entry_cancellation"}
                if not mgr.active_position:
                    return {"action": "entry_closed"}
            if pos.status == "EXIT_UNCERTAIN":
                mgr.reconcile(now)
                return {"action": "operator_reconciliation_required"}
            if not mandatory and pos.status == "OPEN" and bid is None:
                self.invalidate_preflight("position_price_unavailable", clear_mapping=False, at=now)
                return {"action": "position_price_unavailable"}
            return mgr.manage_open_position(bid, now)
        except (MegaBullNetworkError, OSError, MegaBullExecutionError) as exc:
            self.invalidate_preflight("position_reconciliation_failed", clear_mapping=False, at=now)
            if (not mgr.uncertain and pos.status != "EXIT_UNCERTAIN" and getattr(pos, "cancel_requested", False) is not True
                    and (isinstance(exc, (MegaBullNetworkError, OSError))
                         or exc.http_status in (429, 500, 502, 503, 504))):
                self.state.errors.append("Paper reconciliation read failed. Position retained for the next check.")
                return {"action": "reconciliation_retry_pending"}
            mgr.uncertain = True
            self.state.crash_uncertain = True
            self.state.execution_failures += 1
            self.state.errors.append(str(exc) if isinstance(exc, MegaBullExecutionError) else "Paper risk action uncertain. Reconcile MegaBull immediately.")
            return {"action": "operator_reconciliation_required"}
        except Exception:
            mgr.uncertain = True
            self.state.crash_uncertain = True
            self.state.execution_failures += 1
            self.state.errors.append("Paper risk action uncertain. Reconcile MegaBull immediately.")
            return {"action": "operator_reconciliation_required"}
        finally:
            self.save_state()
            if self.use_db and self._ledger_count != len(mgr.completed_trades):
                try:
                    self._sync_closes()
                except Exception:
                    self.invalidate_preflight("ledger_sync_pending", clear_mapping=False, at=now)
                    self.state.errors.append("Paper ledger sync pending. Verify local PostgreSQL and fill records.")

    def _follow_research_depth(self, chains, now, *, snapshot=None):
        """Bound follow-up calls after exit monitoring and candidate depth, including failed attempts."""
        if now.second >= 45:
            return
        if snapshot is None:
            with self.lock:
                snapshot = list(self._research_pending.values()), dict(self.contracts)
        pending, contracts = snapshot
        observed = {row["symbol"] for chain in chains.values() for row in chain["contracts"]}
        tracked = {row["symbol"] for chain in chains.values() for row in chain.get("exit_marks", [])}
        prior_minute = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
        deadline = time.monotonic() + max(0, min(5, 45 - now.second))
        attempted = set()
        local = now.astimezone(IST)
        remaining_minutes = max(0, 15 * 60 + 30 - local.hour * 60 - local.minute)
        for study in pending:
            quota = self.fyers.rate_limiter.status()
            if quota["daily_guard_limit"] - quota["daily_requests_used"] <= 12 * remaining_minutes + 12:
                return
            if len(attempted) >= 6 or time.monotonic() >= deadline:
                return
            symbol = study["symbol"]
            spec = contracts.get(symbol)
            if (symbol in attempted or symbol in observed or symbol in tracked or not spec or spec["fy_token"] != study["fy_token"]
                    or spec["master_sha256"] != study["master_sha256"]
                    or ("last_minute" in study and datetime.fromisoformat(study["last_minute"]) != prior_minute)):
                continue
            name = next((n for n in SYMBOLS if symbol.startswith("NSE:" + n)), None)
            if not name or name not in chains:
                continue
            attempted.add(symbol)
            try:
                depth = self.fyers.get_depth(symbol)
                row = {**depth, **spec, "side": symbol[-2:]}
                received = datetime.fromisoformat(depth["observed_at_utc"])
                if (depth["symbol"] == symbol and executable_quote(row, name)
                        and received.replace(second=0, microsecond=0) == now.replace(second=0, microsecond=0)):
                    chains[name].setdefault("exit_marks", []).append(row)
                    tracked.add(symbol)
            except (LiveDataError, OSError, ValueError, KeyError, TypeError):
                self.state.errors.append("FYERS follow-up depth unavailable for a hypothetical selection.")

    def poll_live_tick(self, at: datetime | None = None) -> dict:
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        started = now
        paired_sha = None
        failure = None
        with self.lock:
            action = self.monitor_position(now)
            mode = self.state.mode
            contracts_snap = dict(self.contracts)
            tokens_snap = dict(self.instrument_tokens)
            pending = [b["position"] for b in self.research_portfolios.values() if b.get("position")]
            pending.extend(self._research_pending.values())
        bars = None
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
                if pending and self.last_poll_minute != minute:
                    follow_at = now if at is not None else datetime.now(timezone.utc)
                    if follow_at.replace(second=0, microsecond=0) == minute:
                        self._follow_research_depth(chains, follow_at, snapshot=(pending, contracts_snap))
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
                        chains = paired
                    paired_sha = record_observation(self.fyers, bars, paired, now)
                    self.last_poll_minute = minute
                else:
                    validate_chains(chains, now)
            self.state.consecutive_data_failures = 0
        except Exception as exc:
            chains = {}
            self.state.consecutive_data_failures += 1
            error = "live_evidence_missing_or_stale"
            failure = str(exc) if isinstance(exc, LiveDataError) else (
                f"FYERS observation failed ({type(exc).__name__}). Check candle order, book timestamps and archive access.")
            self.state.errors.append(failure)
        with self.lock:
            if bars and all(bars.values()):
                self.nifty_bars = bars["NIFTY"][-240:]
                self.banknifty_bars = bars["BANKNIFTY"][-240:]
            if mode != self.state.mode:
                error = "mode_changed_during_poll"
            if at is None:
                now = datetime.now(timezone.utc)
            return self.step_market_tick(at=now, option_chains=chains, data_error=error,
                                         observation_attempt=dict(paired_sha256=paired_sha, attempt=self._attempt_count or 1,
                                                                  started_utc=started.isoformat(), requested_minute=minute.isoformat(),
                                                                  finished_utc=now.isoformat(), failure=failure),
                                         risk_action=action, risk_checked=True, realtime=at is None)

    def _roll_session(self, session, now):
        self.state.active_session = session
        self.state.pre_market_passed = self.state.post_market_done = False
        self.state.consecutive_data_failures = 0
        self.state.execution_failures = self.state.risk_interventions = 0
        self._next_eod_retry = None
        self._eod_retries = 0
        self.state.decision_log.clear()
        self._research_pending.clear()
        self.nifty_bars.clear()
        self.banknifty_bars.clear()
        self.latest_intel = None
        self.latest_option_chains.clear()
        self.last_poll_minute = None
        self.contracts = {}
        if self._master_read is not None:
            self._master_read.cancel()
            self._master_read = None
        self._master_day = None
        self.invalidate_preflight("session_start", at=now)

    def advance_session(self, at: datetime | None = None, *, create_backup=True):
        """Run one calendar cycle. The live loop calls this even on idle days."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        phase = market_phase(now)
        session, name = phase["session"], phase["phase"]
        self.detect_uncertain_restart()
        with self.lock:
            if self.state.active_session != session:
                self._roll_session(session, now)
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
                if self._next_eod_retry and now >= self._next_eod_retry:
                    self._eod_retries += 1
                    return self.run_post_market(now, create_backup=False)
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
                    self.invalidate_preflight("fyers_credentials_changed", clear_mapping=False, at=now)
            except Exception:
                self.invalidate_preflight("fyers_refresh_failed", clear_mapping=False, at=now)
                self.state.errors.append("FYERS credentials could not be refreshed.")
            if active and self.fyers and self.fyers._managed and not self.contracts:
                self._check_master(now, phase, {}, [], [], background=True)
            if (not active and name != "square_off_window"
                    and (not self.state.pre_market_passed or self._prepared_mode != self.state.mode
                         or (self.fyers and self.fyers._managed and not self.contracts))):
                try:
                    self.run_pre_market(now, background=True)
                    self.state.last_phase = name
                except Exception as exc:
                    self.invalidate_preflight("verification_interrupted", clear_mapping=False, at=now)
                    self.state.pre_market_blockers = [f"Pre-market checks interrupted ({type(exc).__name__}). Retrying next cycle."]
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
                backup_info = {"status": "failed", "category": type(exc).__name__}
                self.state.errors.append(f"Daily backup failed ({type(exc).__name__}, OS code {getattr(exc, 'errno', None)}). Check disk and local PostgreSQL.")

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
        try:
            _, _, _, complete, inventory = load_observations(self.var_root / "live")
            inventory.update(evidence_sha256=complete["sha256"], as_of=now.isoformat())
            progress = qualification_snapshot(self, inventory_summary(inventory, now, "closed"),
                                              inventory.get("lot_sizes", []))
            evaluations = {row["strategy_id"]: row["evaluation"] for row in progress["strategies"]}
            for row in progress["strategies"]:
                # Retain the digest and check summaries. The registry holds the full replay.
                q = row.pop("qualification", None) or {}
                row["qualification_sha256"] = q.get("qualification_sha256")
                row["adjusted_t_threshold"] = q.get("adjusted_t_threshold")
                row["historical_development"] = q.get("backtest_metrics")
                row["assessed_evidence"] = q.get("evidence")
        except Exception as exc:
            progress = dict(status="unavailable", category=type(exc).__name__)
            evaluations = {}
            self.state.errors.append("End-of-day assessment summary unavailable. Inspect evidence and registry.")
        blockers = ["entries_closed"]
        if self.state.mode != "paper":
            blockers.append("mode_disables_entries")
        if not any(s["paper_authorized"] for s in progress.get("strategies", [])):
            blockers.append("no_verified_strategy_authorization")
        if not self.state.pre_market_passed:
            blockers.append("pre_market_checks_required")
        if not reconcile_info or not reconcile_info.get("reconciled"):
            blockers.append("reconciliation_unverified")
        progress.update(paper_ready=False, paper_blockers=blockers,
                        last_decision_blockers=self.state.decision_log[-1]["blockers"] if studies else [])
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
        delivery = "pending" if self.use_db else "registry_unconfigured"
        if (progress.get("strategies") and all(r["assessment_status"] == "completed" and not r["reassessment_running"]
                                               for r in progress["strategies"])):
            delivery = "completed"
        # Preserve top-level summary fields expected by existing runtime/test consumers.
        report = {
            **eod,
            "assessment_delivery": delivery,
            "external_interventions": dict(self.exec_mgr.external_reviews) if self.exec_mgr else {},
            "financial_result_basis": "verified strategy closes",
            "last_broker_observation": self.exec_mgr.last_account if self.exec_mgr else None,
            "policy": asdict(APPROVED_POLICY),
            "policy_sha256": policy_fingerprint(),
            "remaining_inr": {k: str(v) for k, v in self.exec_mgr.risk_limits().items()} if self.exec_mgr else None,
            "provider_operations": ops,
            "qualification_progress": progress,
            "independent_simulation_trades": {
                k: [t for t in b.get("trades", []) if t["entry_day"] == day]
                for k, b in self.research_portfolios.items()
            },
            "strategy_evaluations": evaluations,
            "evidence_coverage": evidence,
            "hypothetical_research": dict(
                evaluations=sum(r["evaluated"] for r in evaluations.values()) if evaluations else None,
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
        retry = self.exec_mgr and not self.exec_mgr.active_position and not self.exec_mgr.uncertain and (
            report["report_status"] == "PROVISIONAL_RECONCILIATION_INCOMPLETE")
        self._next_eod_retry = now + timedelta(minutes=2 ** self._eod_retries) if retry and self._eod_retries < 3 else None
        self.state.post_market_done = True
        self.state.last_phase = "post_market"
        self.save_state()
        if self.on_eod_report is not None and (self._eod_retries == 0 or not retry):
            try:
                self.on_eod_report(report)
            except Exception:
                self.state.errors.append("End-of-day notification failed. Review the local daily report.")
        return report

"""Read-only qualification progress for the dashboard, Strategy Lab and Telegram."""

from collections import Counter
from dataclasses import asdict
from datetime import datetime

from .archive import json_digest
from .costs import policy_fingerprint
from .feasibility import feasibility
from .history import IST
from .paper_ledger import evaluate_forward
from .session_evidence import ASSESSMENT_VERSION, session_coverage
from .validation import DEFAULT_CRITERIA


def registry_snapshot(strategies):
    """Use one repeatable read. No migrations, reservations, evaluations of holdouts or writes."""
    from .catalog import database

    rows = {}
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        records = conn.execute("""SELECT strategy_id, strategy_version, lifecycle_state, parameters,
                                  qualification_sha256, qualification_report, updated_at
                                  FROM trading_audit.strategy_registry""").fetchall()
        registered = {(s.strategy_id, s.version): s for s in strategies}
        for sid, version, state, params, sha, report, stamp in records:
            strategy = registered.get((sid, version))
            if not strategy:
                continue
            row = rows[sid] = dict(status="pending", report=None, assessed_at=None, forward=None)
            if (report or {}).get("holdout_reserved"):
                row["status"] = "interrupted_holdout_locked"
                continue
            if not report and not sha:
                continue
            try:
                if (not sha or sha != report["qualification_sha256"] or report["strategy_id"] != sid
                        or version != report["strategy_version"] or params != strategy.parameters
                        or report["parameters"] != params
                        or sha != json_digest({k: v for k, v in report.items() if k != "qualification_sha256"})):
                    raise ValueError
                row.update(report=report, assessed_at=stamp.isoformat(), status="completed")
                if state not in ("candidate", "paper_entry_eligible"):
                    row["status"] = "restricted"
                elif report["lifecycle_state"] != state or report["stage_a_eligible"] != (state == "paper_entry_eligible"):
                    raise ValueError
                elif (report.get("policy_sha256") != policy_fingerprint()
                      or report.get("assessment_version") != ASSESSMENT_VERSION
                      or report.get("criteria") != asdict(DEFAULT_CRITERIA)):
                    row["status"] = ("stale_frozen_holdout" if report.get("walk_forward", {}).get("holdout_sessions")
                                     else "reassessment_required")
                forward = evaluate_forward(conn, sid, version, sha)
                if state == "candidate" and forward["observed_paper_trades"]:
                    raise ValueError
                if state == "candidate":
                    forward = dict(status="awaiting_stage_a", observed_paper_trades=0)
                row["forward"] = forward
            except (KeyError, TypeError, ValueError, ArithmeticError):
                row["status"] = "verification_failed"
    return rows


def inventory_summary(inventory, at, phase):
    day = at.astimezone(IST).date()
    if inventory is None:
        return dict(status="unavailable", session=day.isoformat(), sessions=[])
    sessions = [r for r in inventory["sessions"] if r["expected_minutes"]]
    current = next((r for r in sessions if r["session"] == day.isoformat()), None)
    if not current:
        current = session_coverage(day, {})
        if current["expected_minutes"]:
            sessions.append(current)
    completed = [r["session"] for r in sessions if r["complete"]]
    incomplete = [r["session"] for r in sessions if not r["complete"] and
                  (r["session"] < day.isoformat() or phase == "closed")]
    return dict(status="verified", session=day.isoformat(), sessions=sessions, current=current,
                total=inventory["valid_paired_minutes"], rejected=inventory["rejected_snapshots"],
                evidence_sha256=inventory["evidence_sha256"],
                historical=inventory["valid_paired_minutes"] - current["captured_minutes"],
                complete=completed, incomplete=incomplete, as_of=inventory["as_of"])


def evaluation_counts(decisions, strategy, session):
    rows = [(d["as_of_utc"], r, d.get("policy_sha256")) for d in decisions
            if datetime.fromisoformat(d["as_of_utc"]).astimezone(IST).date().isoformat() == session
            for r in d.get("research", {}).get("strategies", [])
            if r["strategy_id"] == strategy.strategy_id and r["version"] == strategy.version]
    attempts = [(at, r, key) for at, r, key in rows if not any(
        b.startswith(("entries_closed", "market_shock_halt", "no_eligible_strategies")) for b in r["blockers"])]
    signals = sum(len(r["signals"]) for _, r, _ in attempts)
    selected = [r["selected"] for _, r, _ in attempts if r["selected"]]
    current = policy_fingerprint()
    return dict(status="observed" if rows else "no_session_records", evaluated=len(attempts),
                skipped=len(rows)-len(attempts), signals=signals, selected=len(selected),
                unselected=signals-len(selected), latest_utc=attempts[-1][0] if attempts else None,
                prior_or_unknown_policy=sum(key != current for _, _, key in attempts),
                latest_plan=selected[-1] if selected else None,
                latest_blockers=attempts[-1][1]["blockers"] if attempts else [],
                eligible_options=(sum(r["eligible_options"] for _, r, _ in attempts)
                                  if attempts and all(r.get("eligible_options") is not None for _, r, _ in attempts) else None),
                rejection_reasons=dict(Counter(rej["reason"].split(" (")[0] for _, r, _ in attempts
                                               for rej in r["rejections"])))


def qualification_snapshot(rt, inventory, sizes, assessment_error=None):
    """Use one read-only registry view for both interactive and closing reports."""
    error = None
    try:
        rows = registry_snapshot(rt.strategies) if rt.use_db else {}
    except Exception:
        rows = {}
        error = "registry_unavailable"
    with rt.lock:
        decisions = list(rt.state.decision_log)
        statuses = rt.assessment_status.copy()
        if not rt.use_db:
            error = "registry_unconfigured"
        elif rt._registry_retry:
            error = "registry_recovery_pending"
        elif assessment_error:
            error = "experiment_error"
        verified = {sid: rt._verified.get(sid) for sid in rt.qualified_strategy_ids}
        if rt.contracts and rt.state.active_session == inventory["session"]:
            sizes = {c["lot_size"] for c in rt.contracts.values() if c.get("lot_size")} or sizes
        pending = len(rt._audit_pending)
    # Never hold the runtime lock during filesystem, database or grid analysis.
    items = [strategy_progress(s, rows.get(s.strategy_id, {}), error or statuses.get(s.strategy_id),
                               verified.get(s.strategy_id), decisions, inventory, sizes) for s in rt.strategies]
    return dict(strategies=items, criteria=asdict(DEFAULT_CRITERIA), experiment_error=error, inventory=inventory,
                next_check="Startup, session rollover and square-off or EOD" if rt.use_db else None,
                pending_audits=pending)


def strategy_progress(strategy, row, runtime_status, verified, decisions, inventory, sizes):
    sid = strategy.strategy_id
    status = row.get("status", "pending")
    report = row.get("report")
    if runtime_status in ("experiment_error", "running", "verification_failed", "registry_recovery_pending",
                          "registry_unconfigured", "registry_unavailable"):
        status = runtime_status
    stale = status in ("stale_frozen_holdout", "reassessment_required")
    if status == "completed":
        if inventory["status"] != "verified":
            status = "evidence_unavailable"
        elif not report["walk_forward"].get("holdout_sessions") and (
                report.get("evidence", {}).get("sessions") != inventory["complete"]
                or report.get("evidence", {}).get("sha256") != inventory["evidence_sha256"]
                or report.get("coverage", {}).get("valid_paired_minutes") != inventory["total"]
                or report.get("coverage", {}).get("rejected_snapshots") != inventory["rejected"]):
            status = "stale_evidence"
            stale = True
    current = status == "completed"
    authorized = bool(current and verified and report["stage_a_eligible"]
                      and verified == report["qualification_sha256"] and row.get("forward")
                      and row["forward"]["status"] != "SUSPENDED")
    q = report if current else None
    wf = q["walk_forward"] if q else {}
    forward = row.get("forward")
    if status == "verification_failed":
        forward = None
    if not current and forward and forward["status"] != "awaiting_stage_a":
        forward = None
    return dict(strategy_id=sid, version=strategy.version, description=strategy.description,
                parameters=strategy.parameters, session=inventory["session"], assessment_status=status,
                assessed_at=row.get("assessed_at"), stale=stale, qualification=q,
                stage_a=q["status"] if q else status, stage_b=forward, paper_authorized=authorized,
                passed_checks=sum(v == "PASSED" for v in q["check_status"].values()) if q else None,
                failed=q["validation_failures"] if q else None,
                insufficient=q["insufficient_checks"] if q else None,
                folds=len(wf["folds"]) if q else None, oos=wf.get("oos_trade_count", 0) if q else None,
                feasibility=feasibility(strategy, sizes),
                evaluation=evaluation_counts(decisions, strategy, inventory["session"]))

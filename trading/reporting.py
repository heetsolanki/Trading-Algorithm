"""Comprehensive End-of-Day Performance Reporting & Machine-Readable Evidence Export."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Sequence

from .archive import json_digest
from .history import IST
from .policy import APPROVED_POLICY


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unavailable"
    mins, secs = divmod(max(0, int(seconds)), 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs}h {mins}m {secs}s"
    return f"{mins}m {secs}s"


def performance_sample(trades):
    pnl = [Decimal(str(t["net_pnl_inr"])) for t in trades]
    wins = sum(p for p in pnl if p > 0)
    losses = -sum(p for p in pnl if p < 0)
    equity = peak = drawdown = Decimal(0)
    regimes = {}
    multiples = []
    for t, p in zip(trades, pnl):
        equity += p
        peak = max(equity, peak)
        drawdown = max(drawdown, peak-equity)
        regime = t.get("regime") or "unknown"
        bucket = regimes.setdefault(regime, dict(completed=0, net_pnl_inr="0"))
        bucket.update(completed=bucket["completed"]+1, net_pnl_inr=str(Decimal(bucket["net_pnl_inr"])+p))
        risk = Decimal(str(t.get("planned_loss_inr") or 0))
        if risk > 0:
            multiples.append(float(p/risk))
    return dict(completed=len(pnl), net_pnl_inr=str(equity), costs_inr=str(sum(Decimal(str(t.get("costs_inr", 0))) for t in trades)),
                win_rate=sum(p > 0 for p in pnl)/len(pnl) if pnl else None,
                expectancy_inr=float(equity/len(pnl)) if pnl else None,
                profit_factor=float(wins/losses) if losses else None, max_drawdown_inr=str(drawdown),
                mean_realized_r=sum(multiples)/len(multiples) if multiples else None, by_regime=regimes)


def paper_samples(trades):
    return {kind: performance_sample([t for t in trades if t.get("execution_class", "qualified_paper") == kind])
            for kind in ("experimental_paper", "qualified_paper")}


def build_eod_report(
    *,
    session_date: str,
    mode: str,
    trades: Sequence[dict],
    decision_log: Sequence[dict],
    reconciliation: dict | None,
    backup_info: dict | None,
    operational_stats: dict | None = None,
    open_position: dict | None = None,
    cumulative_realized_pnl: Decimal = Decimal("0.00"),
    prior_equity: Decimal | None = None,
    unrealized_pnl: Decimal | None = None,
    generated_at: datetime | None = None,
) -> dict:
    """Build an honest, reconciled-aware EOD performance report from actual recorded evidence."""
    now = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start_cap = Decimal(APPROVED_POLICY.starting_capital_inr)
    opening_eq = prior_equity if prior_equity is not None else start_cap

    gross_total = Decimal("0.00")
    costs_total = Decimal("0.00")
    net_total = Decimal("0.00")
    wins: list[Decimal] = []
    losses: list[Decimal] = []
    breakeven: int = 0
    durations: list[float] = []
    r_multiples: list[float] = []

    # Max drawdown across today's trades from session opening equity.
    running = opening_eq
    peak = running
    max_dd = Decimal("0.00")

    strat_stats: dict[str, dict[str, Any]] = {}

    def _strat_bucket(sid: str, ver: str = "unknown") -> dict[str, Any]:
        key = f"{sid}@{ver}" if ver else sid
        if key not in strat_stats:
            strat_stats[key] = {
                "strategy_id": sid,
                "strategy_version": ver,
                "signals_generated": 0,
                "qualifying_signals": 0,
                "times_selected": 0,
                "trades_executed": 0,
                "winning_trades": 0,
                "losing_trades": 0,
                "rejected_opportunities": 0,
                "gross_pnl_inr": Decimal("0.00"),
                "net_pnl_inr": Decimal("0.00"),
                "rejection_reasons": Counter(),
                "regimes_encountered": set(),
            }
        return strat_stats[key]

    for dec in decision_log:
        conds = dec.get("market_conditions") or {}
        regimes_now = {
            conds.get("nifty_regime"),
            conds.get("banknifty_regime"),
        } - {None, "unknown"}

        for sig in dec.get("signals_considered", []):
            b = _strat_bucket(sig.get("strategy_id", "unknown"), sig.get("strategy_version", "unknown"))
            b["signals_generated"] += 1
            b["qualifying_signals"] += 1
            if sig.get("regime"):
                b["regimes_encountered"].add(sig["regime"])
            b["regimes_encountered"].update(regimes_now)

        sel = dec.get("selected_opportunity")
        if sel:
            b = _strat_bucket(sel.get("strategy_id", "unknown"), sel.get("strategy_version", "unknown"))
            b["times_selected"] += 1

        for rej in dec.get("rejected_alternatives", []):
            sid = rej.get("strategy_id")
            if sid:
                # Match existing version bucket if present, else unknown.
                matched_keys = [k for k in strat_stats if k.startswith(f"{sid}@")]
                b = strat_stats[matched_keys[0]] if matched_keys else _strat_bucket(sid, "unknown")
                b["rejected_opportunities"] += 1
                if rej.get("reason"):
                    b["rejection_reasons"][rej["reason"]] += 1

    for t in trades:
        g = Decimal(str(t.get("gross_pnl_inr", "0.00")))
        c = Decimal(str(t.get("costs_inr", "0.00")))
        n = Decimal(str(t.get("net_pnl_inr", "0.00")))
        gross_total += g
        costs_total += c
        net_total += n

        running += n
        if running > peak:
            peak = running
        max_dd = max(max_dd, peak - running)

        if n > 0:
            wins.append(n)
        elif n < 0:
            losses.append(n)
        else:
            breakeven += 1

        t_open = _parse_iso(t.get("opened_at_utc") or t.get("entry_time_utc"))
        t_close = _parse_iso(t.get("closed_at_utc") or t.get("exit_time_utc"))
        if t_open and t_close:
            durations.append((t_close - t_open).total_seconds())

        planned = Decimal(str(t.get("planned_loss_inr", "0")))
        if planned > 0:
            r_multiples.append(float(n / planned))

        b = _strat_bucket(t.get("strategy_id", "unknown"), t.get("strategy_version", "unknown"))
        b["trades_executed"] += 1
        if n > 0:
            b["winning_trades"] += 1
        elif n < 0:
            b["losing_trades"] += 1
        b["gross_pnl_inr"] += g
        b["net_pnl_inr"] += n
        if t.get("regime"):
            b["regimes_encountered"].add(t["regime"])

    ending_eq = opening_eq + net_total
    daily_ret_pct = float((net_total / opening_eq) * Decimal("100")) if opening_eq > 0 else None

    total_trades = len(trades)
    win_rate = round(len(wins) / total_trades, 4) if total_trades > 0 else None
    avg_win = str((sum(wins, Decimal("0")) / len(wins)).quantize(Decimal("0.01"))) if wins else None
    avg_loss = str((sum(losses, Decimal("0")) / len(losses)).quantize(Decimal("0.01"))) if losses else None
    largest_win = str(max(wins).quantize(Decimal("0.01"))) if wins else None
    largest_loss = str(min(losses).quantize(Decimal("0.01"))) if losses else None

    sum_wins = sum(wins, Decimal("0"))
    sum_losses_abs = abs(sum(losses, Decimal("0")))
    if total_trades == 0:
        profit_factor = None
    elif sum_losses_abs > 0:
        profit_factor = round(float(sum_wins / sum_losses_abs), 4)
    else:
        profit_factor = None  # Avoid inventing infinite PF when zero losses occurred.

    avg_hold_sec = (sum(durations) / len(durations)) if durations else None
    avg_rr = round(sum(r_multiples) / len(r_multiples), 4) if r_multiples else None

    # Reconciliation & provisional status.
    ops = operational_stats or {}
    open_orders_count = int((reconciliation or {}).get("open_orders", 0) or 0)
    open_pos_count = int((reconciliation or {}).get("open_positions", 0) or (1 if open_position else 0))
    reconciled_ok = bool(
        reconciliation is not None
        and reconciliation.get("reconciled") is True
        and open_orders_count == 0
        and open_pos_count == 0
    )
    unresolved_reasons: list[str] = []
    if reconciliation is None:
        unresolved_reasons.append("paper_reconciliation_unavailable")
    elif not reconciliation.get("reconciled"):
        unresolved_reasons.append(reconciliation.get("reason") or "reconciliation_uncertain")
    if open_pos_count > 0:
        unresolved_reasons.append(f"remaining_open_positions:{open_pos_count}")
    if open_orders_count > 0:
        unresolved_reasons.append(f"unresolved_orders:{open_orders_count}")

    report_status = "FINAL_RECONCILED" if reconciled_ok else "PROVISIONAL_RECONCILIATION_INCOMPLETE"

    strategy_summary = [
        {
            "strategy_id": v["strategy_id"],
            "strategy_version": v["strategy_version"],
            "signals_generated": v["signals_generated"],
            "qualifying_signals": v["qualifying_signals"],
            "times_selected": v["times_selected"],
            "trades_executed": v["trades_executed"],
            "winning_trades": v["winning_trades"],
            "losing_trades": v["losing_trades"],
            "rejected_opportunities": v["rejected_opportunities"],
            "gross_pnl_inr": str(v["gross_pnl_inr"].quantize(Decimal("0.01"))),
            "net_pnl_inr": str(v["net_pnl_inr"].quantize(Decimal("0.01"))),
            "rejection_reasons": dict(v["rejection_reasons"]),
            "regimes_encountered": sorted(v["regimes_encountered"]),
        }
        for _, v in sorted(strat_stats.items())
    ]

    aggregated_rejections = Counter()
    for dec in decision_log:
        for b in dec.get("blockers", []):
            aggregated_rejections[b] += 1
        for r in dec.get("rejected_alternatives", []):
            if r.get("reason"):
                aggregated_rejections[r["reason"]] += 1

    report = {
        "session_date": session_date,
        "generated_at_utc": now.isoformat(),
        "generated_at_ist": now.astimezone(IST).isoformat(),
        "mode": mode,
        "report_status": report_status,
        "reconciled": reconciled_ok,
        "unresolved_issues": unresolved_reasons,
        "financial_performance": {
            "starting_capital_inr": str(start_cap.quantize(Decimal("0.01"))),
            "session_opening_equity_inr": str(opening_eq.quantize(Decimal("0.01"))),
            "ending_equity_inr": str(ending_eq.quantize(Decimal("0.01"))),
            "gross_realized_pnl_inr": str(gross_total.quantize(Decimal("0.01"))),
            "recorded_costs_inr": str(costs_total.quantize(Decimal("0.01"))),
            "net_realized_pnl_inr": str(net_total.quantize(Decimal("0.01"))),
            "daily_return_pct": round(daily_ret_pct, 4) if daily_ret_pct is not None else None,
            "cumulative_realized_pnl_inr": str(cumulative_realized_pnl.quantize(Decimal("0.01"))),
            "unrealized_pnl_inr": str(unrealized_pnl.quantize(Decimal("0.01"))) if unrealized_pnl is not None else None,
        },
        "trading_performance": {
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "breakeven_trades": breakeven,
            "win_rate": win_rate,
            "avg_winning_trade_inr": avg_win,
            "avg_losing_trade_inr": avg_loss,
            "largest_winning_trade_inr": largest_win,
            "largest_losing_trade_inr": largest_loss,
            "profit_factor": profit_factor,
            "max_drawdown_inr": str(max_dd.quantize(Decimal("0.01"))),
            "avg_holding_duration_seconds": round(avg_hold_sec, 1) if avg_hold_sec is not None else None,
            "avg_holding_duration": _fmt_duration(avg_hold_sec),
            "realized_avg_r_multiple": avg_rr,
        },
        "strategy_performance": strategy_summary,
        "aggregated_rejections": dict(aggregated_rejections),
        "operational_performance": {
            "decisions_evaluated": len(decision_log),
            "connection_failures": int(ops.get("connection_failures", 0)),
            "recorded_downtime_seconds": round(float(ops.get("downtime_seconds", 0.0)), 1),
            "data_quality_issues": int(ops.get("data_quality_issues", 0)),
            "execution_failures": int(ops.get("execution_failures", 0)),
            "risk_interventions": int(ops.get("risk_interventions", 0)),
            "remaining_open_positions": open_pos_count,
            "unresolved_orders": open_orders_count,
            "reconciliation_status": "reconciled" if reconciled_ok else ("incomplete" if reconciliation else "unavailable"),
            "backup_status": "completed" if (backup_info and backup_info.get("backup_sha256")) else ("not_run" if backup_info is None else "failed"),
            "backup_sha256": backup_info.get("backup_sha256") if backup_info else None,
        },
        "trades": list(trades),
    }
    report["paper_execution_samples"] = paper_samples(trades)
    report["report_sha256"] = json_digest(report)
    return report


def export_eod_evidence_json(
    report: dict,
    *,
    decision_log: Sequence[dict],
    operational_events: Sequence[dict] = (),
) -> bytes:
    """Serialize sanitized machine-readable EOD evidence JSON (zero credentials)."""
    payload = {
        "format_version": 1,
        "report": report,
        "decisions": list(decision_log),
        "operational_events": list(operational_events),
    }
    return json.dumps(payload, indent=2, default=str).encode("utf-8")


def export_eod_trades_csv(trades: Sequence[dict]) -> bytes:
    """Export tabular trade evidence linked by stable intent_id / trade_id."""
    buf = io.StringIO()
    fields = [
        "intent_id", "strategy_id", "strategy_version", "underlying", "option_symbol",
        "side", "units", "opened_at_utc", "closed_at_utc", "entry_price", "exit_price",
        "stop_price", "target_price", "exit_reason", "gross_pnl_inr", "costs_inr",
        "net_pnl_inr", "planned_loss_inr", "regime",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for t in trades:
        writer.writerow(t)
    return buf.getvalue().encode("utf-8")

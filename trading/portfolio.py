"""Transactional risk accounting for the fixed-capital paper portfolio."""

import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal, localcontext
from uuid import UUID, uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .catalog import _schema, database
from .costs import policy_fingerprint
from .calendar import march_fo_phase
from .history import IST
from .policy import APPROVED_POLICY as POLICY, LongLot, assess_long_position


@dataclass(frozen=True)
class PortfolioSnapshot:
    """Inputs from one reconciliation of the strategy allocation, including costs to date."""
    evidence_id: str
    observed_at: datetime
    opening_equity: Decimal
    cash: Decimal
    position_value: Decimal
    realized_gross: Decimal
    unrealized: Decimal
    costs: Decimal
    open_risk: Decimal
    open_positions: int
    pending_entries: int
    completed_today: int
    pending_exits: int | None = None

    def report(self):
        if not re.fullmatch(r"[0-9a-f]{64}", self.evidence_id) or self.observed_at.utcoffset() is None:
            raise ValueError("Reconciliation needs an evidence digest and timezone-aware observation time")
        values = asdict(self)
        if self.pending_exits is None:
            del values["pending_exits"]
        elif type(self.pending_exits) is not int or self.pending_exits < 0:
            raise ValueError("Invalid pending exit count")
        for key in ("opening_equity", "cash", "position_value", "realized_gross", "unrealized", "costs", "open_risk"):
            value = values[key]
            if not isinstance(value, Decimal) or not value.is_finite() or value.as_tuple().exponent < -8 or value.adjusted() > 18:
                raise ValueError("Invalid portfolio monetary amount")
            values[key] = str(value)
        if (min(self.costs, self.open_risk, self.position_value) < 0
                or any(type(n) is not int or n < 0 for n in (self.open_positions, self.pending_entries, self.completed_today))
                or (not self.open_positions and (self.unrealized or self.position_value))
                or (not self.open_positions and not self.pending_entries and self.open_risk)):
            raise ValueError("Inconsistent portfolio balances or exposure")
        with localcontext() as ctx:
            ctx.prec = 80
            equity = self.cash + self.position_value
            if equity != POLICY.starting_capital_inr + self.realized_gross + self.unrealized - self.costs:
                raise ValueError("Cash and marked holdings disagree with net allocation equity")
            values.update(equity=str(equity), daily_loss=str(max(Decimal(0), self.opening_equity - equity)),
                          baseline_drawdown=str(max(Decimal(0), POLICY.starting_capital_inr - equity)))
        values.update(session=self.observed_at.astimezone(IST).date().isoformat(),
                      observed_at=self.observed_at.astimezone(timezone.utc).isoformat())
        return values


def _control(conn, *, lock=False):
    if lock:
        conn.execute("SELECT singleton FROM trading_audit.portfolio_control WHERE singleton FOR UPDATE")
    sql = """SELECT c.*, s.snapshot, p.result AS reservation FROM trading_audit.portfolio_control c
             LEFT JOIN trading_audit.portfolio_snapshot s USING (evidence_id)
             LEFT JOIN trading_audit.portfolio_check p ON c.active_intent=p.intent_id WHERE c.singleton"""
    with conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(sql).fetchone()
    if row is None:
        raise ValueError("Portfolio control record is missing")
    return row


def portfolio_status(*, initialize=False):
    with database() as conn:
        _schema(conn, install=initialize, portfolio=initialize)
        exists, = conn.execute("SELECT EXISTS(SELECT 1 FROM trading_audit.migration WHERE version=3)").fetchone()
        row = _control(conn) if exists else {}
    return dict(initialized=exists, latest_snapshot=row.get("snapshot"), active_reservation=row.get("reservation"),
                uncertain=row.get("uncertain", True),
                close_review_required=bool((row.get("snapshot") or {}).get("close_review_required")),
                daily_stop=row.get("daily_stop", False), intervention_required=row.get("intervention_required", False),
                starting_capital_inr=POLICY.starting_capital_inr, decision="NO TRADE", entries_enabled=False)


def close_report(day: date):
    """Return only stored close-time observations for this IST session in observation order."""
    start = datetime.combine(day, time.min, IST)
    schedule = march_fo_phase(start)
    with database() as conn:
        _schema(conn, install=False)
        initialized, = conn.execute("SELECT EXISTS(SELECT 1 FROM trading_audit.migration WHERE version=3)").fetchone()
        rows = []
        if initialized:
            rows = conn.execute("""SELECT snapshot FROM trading_audit.portfolio_snapshot
                                   WHERE snapshot->>'session'=%s AND snapshot->'session_close'->>'phase'='closed'
                                   ORDER BY observed_at""", (day.isoformat(),)).fetchall()
    observations = [dict(evidence_id=s["evidence_id"], observed_at=s["observed_at"],
                         close_review_required=s["close_review_required"], **s["session_close"])
                    for (s,) in rows]
    return dict(session=day.isoformat(), ledger_initialized=initialized, scheduled_close_ist=schedule.get("close_ist"),
                schedule_status="scheduled trading day" if "close_ist" in schedule else schedule["phase"],
                status=observations[-1]["status"] if observations else "no verified close observation",
                close_review_required=observations[-1]["close_review_required"] if observations else None,
                observations=observations, decision="NO TRADE", entries_enabled=False)


def _close_check(schedule, account, active):
    reasons = []
    if account.open_positions:
        reasons.append("open position")
    if account.pending_entries:
        reasons.append("pending entry")
    if account.pending_exits is None:
        reasons.append("exit order state unknown")
    elif account.pending_exits:
        reasons.append("pending exit")
    if active:
        reasons.append("unresolved reservation")
    phase = schedule["phase"]
    if phase == "closed":
        status = "flat at observation" if not reasons else "close requires reconciliation"
    elif phase == "open":
        status = "manage exposure before close" if reasons else "flat during session"
    else:
        status = "outside reviewed trading window"
    return dict(schedule, status=status, reasons=reasons, active_reservation=str(active) if active else None)


class PortfolioLedger:
    """One reconciler lifetime. A new owner needs fresh evidence before reserving risk."""

    def __init__(self):
        self.instance = uuid4()

    def mark_uncertain(self):
        self.instance = uuid4()
        with database() as conn:
            conn.execute("UPDATE trading_audit.portfolio_control SET uncertain=true WHERE singleton")

    def reconcile(self, account: PortfolioSnapshot, *, resolved_intent: UUID | None = None, disposition=None):
        """Only a confirmed terminal entry outcome can release the local reservation."""
        try:
            self._accept_snapshot(account, resolved_intent, disposition)
        except ValueError:
            self.mark_uncertain()
            raise

    def _accept_snapshot(self, account, resolved_intent, disposition):
        report = account.report()
        if (resolved_intent is None) != (disposition is None) or disposition not in (None, "cancelled", "rejected", "filled"):
            raise ValueError("Resolution requires a reservation and a confirmed terminal entry outcome")
        report.update(resolved_intent=str(resolved_intent) if resolved_intent else None, disposition=disposition)
        with database() as conn:
            state = _control(conn, lock=True)
            prior = state["snapshot"]
            if prior and prior["evidence_id"] == account.evidence_id:
                inputs = {k: v for k, v in prior.items() if k not in ("session_close", "close_review_required")}
                if inputs != report:
                    raise ValueError("Reconciliation evidence was reused with different contents")
                return
            same_day = prior and prior["session"] == report["session"]
            if prior and (account.observed_at <= datetime.fromisoformat(prior["observed_at"])
                          or account.costs < Decimal(prior["costs"])):
                raise ValueError("Reconciliation time or cumulative costs regressed")
            if same_day and (Decimal(prior["opening_equity"]) != account.opening_equity
                             or account.completed_today < prior["completed_today"]):
                raise ValueError("Session opening equity or completed trade count changed inconsistently")
            if (same_day and prior["open_positions"] > account.open_positions
                    and account.completed_today - prior["completed_today"] < prior["open_positions"] - account.open_positions):
                raise ValueError("A closed position requires a reconciled completed trade")
            if resolved_intent and state["active_intent"] != resolved_intent:
                raise ValueError("Terminal outcome does not match the active reservation")
            if disposition == "filled" and not account.open_positions:
                original, = conn.execute("""SELECT s.snapshot FROM trading_audit.portfolio_check p
                    JOIN trading_audit.portfolio_snapshot s ON s.evidence_id=p.request->>'evidence_id'
                    WHERE p.intent_id=%s""", (resolved_intent,)).fetchone()
                if original["session"] != report["session"] or account.completed_today <= original["completed_today"]:
                    raise ValueError("Confirmed fill needs a reconciled position or completed trade")
            daily_stop = bool(same_day and state["daily_stop"]) or Decimal(report["daily_loss"]) >= POLICY.daily_loss_limit_inr
            drawdown = Decimal(report["baseline_drawdown"]) >= POLICY.baseline_drawdown_limit_inr
            active = None if resolved_intent else state["active_intent"]
            schedule = march_fo_phase(account.observed_at)
            check = _close_check(schedule, account, active)
            prior_exposure = prior and (prior["open_positions"] or prior["pending_entries"] or prior.get("pending_exits")
                                        or state["active_intent"])
            report.update(session_close=check, close_review_required=bool(
                (prior and prior.get("close_review_required")) or (not same_day and prior_exposure)
                or (schedule["phase"] in ("closed", "before open", "non-trading day") and account.open_positions)))
            conn.execute("INSERT INTO trading_audit.portfolio_snapshot VALUES (%s,%s,%s)",
                         (account.evidence_id, account.observed_at, Jsonb(report)))
            conn.execute("""UPDATE trading_audit.portfolio_control SET evidence_id=%s, reconciler=%s, uncertain=false,
                            active_intent=%s, daily_stop=%s, intervention_required=intervention_required OR %s
                            WHERE singleton""", (account.evidence_id, self.instance, active,
                                                 daily_stop, drawdown))

    def reserve(self, intent_id: UUID, evidence_id: str, symbol: str, lot: LongLot, at: datetime, *, lots=1):
        """Reserve a costed whole-lot quantity locally at its reconciliation timestamp."""
        if not isinstance(intent_id, UUID) or at.utcoffset() is None:
            raise ValueError("Expected a stable intent UUID and timezone-aware decision time")
        if not re.fullmatch(r"NSE:(?:BANKNIFTY|NIFTY)[0-9][A-Z0-9]*(?:CE|PE)", symbol) or lot.side != "BUY " + symbol[-2:]:
            raise ValueError("Expected a matching long NIFTY or BANKNIFTY option")
        sizing = assess_long_position(lot, lots)
        request = dict(policy_sha256=policy_fingerprint(), evidence_id=evidence_id, symbol=symbol, lots=lots, at=at.astimezone(timezone.utc).isoformat(),
                       lot={k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(lot).items()})
        with database() as conn:
            state = _control(conn, lock=True)
            old = conn.execute("SELECT request, result FROM trading_audit.portfolio_check WHERE intent_id=%s",
                               (intent_id,)).fetchone()
            if old:
                if old[0] != request:
                    raise ValueError("Intent ID already belongs to a different request")
                return dict(old[1], currently_reserved=state["active_intent"] == intent_id)
            snapshot = state["snapshot"]
            reasons = []
            if (not snapshot or evidence_id != state["evidence_id"] or state["uncertain"]
                    or state["reconciler"] != self.instance or request["at"] != snapshot["observed_at"]):
                reasons.append("fresh reconciliation required")
            if state["daily_stop"]:
                reasons.append("daily loss stop")
            if state["intervention_required"]:
                reasons.append("drawdown intervention required")
            if state["active_intent"]:
                reasons.append("entry already reserved")
            if sizing["status"] != "WITHIN LOT LIMITS":
                reasons.append("proposed quantity exceeds policy")
            if snapshot:
                if march_fo_phase(at)["phase"] != "open":
                    reasons.append("outside reviewed F&O trading session")
                if snapshot.get("close_review_required"):
                    reasons.append("prior session exposure requires review")
                if snapshot.get("pending_exits") != 0:
                    reasons.append("exit order pending or unverified")
                if snapshot["pending_entries"] + snapshot["open_positions"] >= POLICY.max_open_positions:
                    reasons.append("position or entry pending")
                if snapshot["completed_today"] >= POLICY.max_completed_trades_per_day:
                    reasons.append("daily trade limit")
                if Decimal(sizing["capital_required_inr"]) > Decimal(snapshot["cash"]):
                    reasons.append("insufficient cash")
                if Decimal(sizing["planned_loss_inr"]) + Decimal(snapshot["open_risk"]) > POLICY.aggregate_open_risk_limit_inr:
                    reasons.append("aggregate risk limit")
                planned = Decimal(sizing["planned_loss_inr"])
                if planned + Decimal(snapshot["daily_loss"]) > POLICY.daily_loss_limit_inr:
                    reasons.append("remaining daily loss limit")
                if planned + Decimal(snapshot["baseline_drawdown"]) > POLICY.baseline_drawdown_limit_inr:
                    reasons.append("remaining baseline drawdown limit")
            result = dict(status="REJECTED" if reasons else "RESERVED", reasons=reasons, sizing=sizing,
                          intent_id=str(intent_id), decision="NO TRADE", entries_enabled=False)
            conn.execute("INSERT INTO trading_audit.portfolio_check VALUES (%s,%s,%s)",
                         (intent_id, Jsonb(request), Jsonb(result)))
            if not reasons:
                conn.execute("UPDATE trading_audit.portfolio_control SET active_intent=%s WHERE singleton", (intent_id,))
            return dict(result, currently_reserved=not reasons)

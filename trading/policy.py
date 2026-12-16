"""Approved policy. Operational inputs cannot override these limits."""

from dataclasses import dataclass
from decimal import Decimal, localcontext


@dataclass(frozen=True, slots=True)
class RiskPolicy:
    starting_capital_inr: int = 50_000
    planned_trade_risk_inr: int = 1_500
    daily_loss_limit_inr: int = 3_000
    baseline_drawdown_limit_inr: int = 7_500
    aggregate_open_risk_limit_inr: int = 1_500
    max_open_positions: int = 1
    max_completed_trades_per_day: int = 3
    initial_min_net_reward_per_risk: int = 2
    overnight_permitted: bool = False
    permitted_entries: tuple[str, ...] = ("BUY CE", "BUY PE")


APPROVED_POLICY = RiskPolicy()
OPTION_TICK = Decimal("0.05")


@dataclass(frozen=True, slots=True)
class LongLot:
    """Contract prices and lot size. Friction is total INR for the proposed quantity on each leg."""
    side: str
    lot_size: int
    entry: Decimal
    stop: Decimal
    target: Decimal
    entry_friction: Decimal
    stop_exit_friction: Decimal
    target_exit_friction: Decimal


def assess_minimum_lot(lot: LongLot | None):
    """Screen planned capital, loss and net reward under the approved initial benchmark."""
    return assess_long_position(lot, 1)


def remaining_limits(daily_pnl=Decimal(0), cumulative_pnl=Decimal(0), open_risk=Decimal(0)):
    """Loss capacity from realized P&L. Profits never expand the approved limits."""
    p = APPROVED_POLICY
    def balance(limit, pnl):
        return max(Decimal(0), Decimal(limit) + min(Decimal(0), pnl))

    limits = dict(daily=balance(p.daily_loss_limit_inr, daily_pnl),
                  aggregate=balance(p.aggregate_open_risk_limit_inr, -open_risk),
                  drawdown=balance(p.baseline_drawdown_limit_inr, cumulative_pnl))
    limits["available_risk"] = min(Decimal(p.planned_trade_risk_inr), *limits.values())
    limits["capital"] = balance(p.starting_capital_inr, cumulative_pnl)
    return limits


def assess_long_position(lot: LongLot | None, lots: int, *, limits=None):
    """Check a whole-lot quantity using its own evidenced fees, taxes and slippage."""
    if type(lots) is not int or lots < 1:
        raise ValueError("Expected a positive whole number of lots")
    if lot is None:
        return dict(status="INSUFFICIENT DATA", reason="missing priced option lot and evidenced costs")
    prices = (lot.stop, lot.entry, lot.target)
    costs = (lot.entry_friction, lot.stop_exit_friction, lot.target_exit_friction)
    if (type(lot.lot_size) is not int or lot.lot_size <= 0
            or any(not isinstance(v, Decimal) or not v.is_finite() for v in (*prices, *costs))
            or not Decimal(0) <= lot.stop < lot.entry < lot.target or min(costs) < 0):
        raise ValueError("Invalid long-option lot, prices or estimated costs")
    with localcontext() as ctx:
        ctx.prec = 80
        units = lot.lot_size * lots
        capital = lot.entry * units + lot.entry_friction
        loss = (lot.entry - lot.stop) * units + lot.entry_friction + lot.stop_exit_friction
        reward = (lot.target - lot.entry) * units - lot.entry_friction - lot.target_exit_friction
        checks = dict(long_only=lot.side in APPROVED_POLICY.permitted_entries,
                      exchange_ticks=all(v % OPTION_TICK == 0 for v in prices),
                      baseline_capital=capital <= APPROVED_POLICY.starting_capital_inr,
                      trade_risk=loss <= APPROVED_POLICY.planned_trade_risk_inr,
                      net_reward_to_risk=reward >= APPROVED_POLICY.initial_min_net_reward_per_risk * loss)
        if limits is not None:
            checks.update({name: loss <= limits[name] for name in ("daily", "aggregate", "drawdown", "available_risk")})
            checks["available_capital"] = capital <= limits["capital"]
    return dict(status="WITHIN LOT LIMITS" if all(checks.values()) else "REJECTED", checks=checks,
                capital_required_inr=str(capital), planned_loss_inr=str(loss), net_reward_inr=str(reward),
                gross_risk_inr=str((lot.entry - lot.stop) * units),
                gross_reward_inr=str((lot.target - lot.entry) * units),
                loss_cost_inr=str(lot.entry_friction + lot.stop_exit_friction),
                win_cost_inr=str(lot.entry_friction + lot.target_exit_friction))

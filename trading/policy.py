"""Approved policy. Operational inputs cannot override these limits."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RiskPolicy:
    starting_capital_inr: int = 50_000
    planned_trade_risk_inr: int = 500
    daily_loss_limit_inr: int = 1_000
    baseline_drawdown_limit_inr: int = 5_000
    aggregate_open_risk_limit_inr: int = 1_000
    max_open_positions: int = 1
    max_completed_trades_per_day: int = 3
    initial_min_net_reward_per_risk: int = 2
    overnight_permitted: bool = False
    permitted_entries: tuple[str, ...] = ("BUY CE", "BUY PE")


APPROVED_POLICY = RiskPolicy()

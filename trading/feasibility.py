"""Deterministic one-lot option price grids, independent of signals and authorization."""

from decimal import Decimal
from functools import lru_cache
from types import SimpleNamespace

from .costs import DEFAULT_COST_SCHEDULE, policy_fingerprint
from .opportunity import TICK, _select_strikes_for_signal
from .policy import APPROVED_POLICY, remaining_limits


def price_grid(stop_fraction, gross_rr, size, cap):
    """Enumerate all possibly passing tick pairs within the selector's 3% spread."""
    limits = remaining_limits()
    limits["available_risk"] = min(limits["available_risk"], Decimal(cap))
    signal = SimpleNamespace(option_side="CE", underlying="NIFTY", stop_loss_pct=stop_fraction,
                             target_rr=gross_rr)
    # Each trade pays two brokerages, GST and at least the larger of the
    # observed half-spread and the slippage floor per unit per leg.
    fees = DEFAULT_COST_SCHEDULE
    rr = APPROVED_POLICY.initial_min_net_reward_per_risk
    tick = float(TICK)
    max_ask = min(APPROVED_POLICY.starting_capital_inr / size,
                  (cap / size + tick) / stop_fraction)
    for spread in range(int(max_ask * .03 / tick) + 1):
        friction = float(2 * fees.brokerage_per_order * (1 + fees.gst_rate)) + (
            max(spread * tick, 2 * float(fees.min_slippage_per_unit)) * size) - .04
        # Allow a full tick of rounding and four paise of fee rounding.
        if (gross_rr - rr) * (cap - friction) + size * tick < (1 + rr) * friction:
            break
        # D <= ask * stop_fraction + spread + tick. Below this D, even
        # brokerage and slippage alone would rule out the trade.
        required = ((1 + rr) * friction - size * tick) / (gross_rr - rr)
        first = max(2, spread + 1, int((required / size / tick - spread - 1) / stop_fraction))
        for ask in range(first, int(max_ask / tick) + 2):
            if spread > .03 * (ask - spread / 2) + 1e-9:
                continue
            quote = dict(side="CE", strike=1, lot_size=size, ask_qty=size,
                         ask=float(ask * TICK), bid=float((ask - spread) * TICK))
            options, _ = _select_strikes_for_signal(signal, [quote], 1, lot_size=size, limits=limits)
            yield from options


@lru_cache(maxsize=128)
def _feasibility(stop, gross, sizes, cap, fingerprint):
    passing = []
    for size in sizes:
        if next(price_grid(stop, gross, size, cap), None) is not None:
            passing.append(size)
    return ("feasible" if passing else "mathematically infeasible", tuple(passing))


def feasibility(strategy, sizes):
    stop = strategy.parameters.get("stop_loss_pct")
    gross = max(2.2, strategy.parameters.get("target_rr", 0))
    if not sizes or not stop or gross <= APPROVED_POLICY.initial_min_net_reward_per_risk:
        return dict(status="unavailable", lot_sizes=[], feasible_sizes=[], gross_target=gross)
    state, passing = _feasibility(stop, gross, tuple(sorted(sizes)), APPROVED_POLICY.planned_trade_risk_inr,
                                  policy_fingerprint())
    return dict(status=state, lot_sizes=sorted(sizes), feasible_sizes=list(passing), gross_target=gross)

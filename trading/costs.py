"""Realistic Indian NSE index-option transaction cost and slippage model."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_HALF_EVEN, localcontext

from .policy import APPROVED_POLICY, LongLot
from .archive import json_digest


PAISA = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class CostSchedule:
    """Statutory and brokerage schedule for NSE equity index options."""

    brokerage_per_order: Decimal = Decimal("20.00")
    stt_sell_rate: Decimal = Decimal("0.0015")         # NSE option sales from April 2026
    exchange_txn_rate: Decimal = Decimal("0.000355299")  # NSE FO options premium rate
    sebi_rate: Decimal = Decimal("0.000001")           # INR 10 per crore
    ipft_rate: Decimal = Decimal("0.000000001")           # NSE IPFT on options premium
    stamp_buy_rate: Decimal = Decimal("0.00003")       # 0.003% on buy-side
    gst_rate: Decimal = Decimal("0.18")                # 18% on brokerage + txn + sebi + ipft
    default_slippage_bps: Decimal = Decimal("25")      # 0.25% conservative fallback when spread unavailable
    min_slippage_per_unit: Decimal = Decimal("0.10")   # 2 NSE option ticks (0.05 each)


DEFAULT_COST_SCHEDULE = CostSchedule()


def policy_fingerprint(schedule=None):
    """Bind qualification and simulated decisions to the complete risk and fee schedule."""
    return json_digest(dict(policy=asdict(APPROVED_POLICY),
                            costs={k: str(v) for k, v in asdict(schedule or DEFAULT_COST_SCHEDULE).items()}))


def _money(value: Decimal) -> Decimal:
    return value.quantize(PAISA, rounding=ROUND_HALF_EVEN)


def leg_charges(
    price: Decimal,
    units: int,
    side: str,
    *,
    schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
) -> dict[str, Decimal]:
    """Calculate exact statutory charges and brokerage for one BUY or SELL option order."""
    if side not in ("BUY", "SELL"):
        raise ValueError("Order side must be BUY or SELL")
    if price < 0 or type(units) is not int or units <= 0:
        raise ValueError("Price must be non-negative and units must be positive integer")

    with localcontext() as ctx:
        ctx.prec = 50
        turnover = price * units
        brokerage = schedule.brokerage_per_order
        exchange_txn = turnover * schedule.exchange_txn_rate
        sebi = turnover * schedule.sebi_rate
        ipft = turnover * schedule.ipft_rate
        stt = (turnover * schedule.stt_sell_rate) if side == "SELL" else Decimal("0")
        stamp = (turnover * schedule.stamp_buy_rate) if side == "BUY" else Decimal("0")
        taxable = brokerage + exchange_txn + sebi + ipft
        gst = taxable * schedule.gst_rate
        total = _money(brokerage + exchange_txn + sebi + ipft + stt + stamp + gst)
        return {
            "turnover": _money(turnover),
            "brokerage": _money(brokerage),
            "exchange_txn": _money(exchange_txn),
            "sebi": _money(sebi),
            "ipft": _money(ipft),
            "stt": _money(stt),
            "stamp_duty": _money(stamp),
            "gst": _money(gst),
            "total_charges": total,
        }


def leg_slippage(
    price: Decimal,
    units: int,
    *,
    bid: Decimal | None = None,
    ask: Decimal | None = None,
    schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
) -> Decimal:
    """Estimate realistic slippage in INR for one leg.

    Uses observed half-spread when bid/ask exist; otherwise falls back to conservative
    disclosed percentage/tick slippage.
    """
    if price <= 0 or units <= 0:
        return Decimal("0.00")
    with localcontext() as ctx:
        ctx.prec = 50
        if bid is not None and ask is not None and Decimal("0") < bid <= ask:
            half_spread = (ask - bid) / Decimal("2")
            per_unit = max(half_spread, schedule.min_slippage_per_unit)
        else:
            bps_slip = price * (schedule.default_slippage_bps / Decimal("10000"))
            per_unit = max(bps_slip, schedule.min_slippage_per_unit)
        return _money(per_unit * units)


def build_costed_long_lot(
    *,
    option_type: str,
    lot_size: int,
    lots: int = 1,
    entry_price: Decimal,
    stop_price: Decimal,
    target_price: Decimal,
    bid: Decimal | None = None,
    ask: Decimal | None = None,
    schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
) -> tuple[LongLot, dict]:
    """Construct a policy.LongLot with complete entry/stop/target statutory charges and slippage."""
    if option_type not in ("CE", "PE"):
        raise ValueError("Option type must be CE or PE")
    units = lot_size * lots
    entry_chg = leg_charges(entry_price, units, "BUY", schedule=schedule)
    stop_chg = leg_charges(stop_price, units, "SELL", schedule=schedule)
    target_chg = leg_charges(target_price, units, "SELL", schedule=schedule)

    entry_slip = leg_slippage(entry_price, units, bid=bid, ask=ask, schedule=schedule)
    stop_slip = leg_slippage(stop_price, units, bid=bid, ask=ask, schedule=schedule)
    target_slip = leg_slippage(target_price, units, bid=bid, ask=ask, schedule=schedule)

    lot = LongLot(
        side=f"BUY {option_type}",
        lot_size=lot_size,
        entry=entry_price,
        stop=stop_price,
        target=target_price,
        entry_friction=entry_chg["total_charges"] + entry_slip,
        stop_exit_friction=stop_chg["total_charges"] + stop_slip,
        target_exit_friction=target_chg["total_charges"] + target_slip,
    )
    breakdown = {
        "entry": {**{k: str(v) for k, v in entry_chg.items()}, "slippage": str(entry_slip)},
        "stop_exit": {**{k: str(v) for k, v in stop_chg.items()}, "slippage": str(stop_slip)},
        "target_exit": {**{k: str(v) for k, v in target_chg.items()}, "slippage": str(target_slip)},
        "slippage_basis": "observed_half_spread" if (bid is not None and ask is not None) else "modeled_conservative_bps",
    }
    return lot, breakdown

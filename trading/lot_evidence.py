"""As-of evidence for one long option lot in an offline decision."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext

from .calendar import march_fo_phase
from .history import IST, SYMBOLS
from .index_features import CALCULATION
from .listings import DAY, SAMPLES
from .option_daily import PRIOR_BHAV, PRIOR_DAY, PRIOR_SHA256, _exchange_rows
from .policy import LongLot, assess_minimum_lot


@dataclass(frozen=True)
class LotRecord:
    """Normalized by a source verifier, with the first evidenced availability time."""
    symbol: str
    instrument_id: str
    session: date
    available_at: datetime | None
    receipt_sha256: str


@dataclass(frozen=True)
class LotTerms(LotRecord):
    underlying: str
    side: str
    expiry: date
    lot_size: int


@dataclass(frozen=True)
class BookQuote(LotRecord):
    observed_at: datetime
    bid: Decimal
    ask: Decimal
    ask_units: int


@dataclass(frozen=True)
class LegCosts:
    """Whole-lot INR charges including taxes and incremental slippage, bound to a dated cost receipt."""
    charges: Decimal
    slippage: Decimal
    session: date
    available_at: datetime | None
    receipt_sha256: str

    def total(self):
        if any(not isinstance(v, Decimal) or not v.is_finite() or v < 0 for v in (self.charges, self.slippage)):
            raise ValueError("Invalid one-lot charges or slippage")
        return self.charges + self.slippage


@dataclass(frozen=True)
class CostedExitPlan(LotRecord):
    """Planned exit bids and cost estimates known at the decision time."""
    quote_sha256: str
    quote_observed_at: datetime
    units: int
    entry_ask: Decimal
    stop_bid: Decimal
    target_bid: Decimal
    entry_cost: LegCosts
    stop_cost: LegCosts
    target_cost: LegCosts


def screen_one_lot(symbol, as_of, *, terms=None, quote=None, plan=None):
    """Screen source-verified inputs. This does not reserve portfolio risk."""
    if as_of.utcoffset() is None:
        raise ValueError("One-lot cutoff must include a UTC offset")
    day = as_of.astimezone(IST).date()
    issues = []
    receipts = {}
    if march_fo_phase(as_of)["phase"] != "open":
        issues.append("outside verified F&O trading hours")
    for name, record in (("contract terms", terms), ("executable quote", quote), ("exit plan and leg costs", plan)):
        if record is None or record.available_at is None:
            issues.append(name + " unavailable at cutoff")
            continue
        if record.available_at.utcoffset() is None:
            raise ValueError("Evidence availability needs a UTC offset")
        if record.available_at > as_of or record.session != day:
            issues.append(name + " unavailable at cutoff")
            continue
        if (record.symbol != symbol or not record.instrument_id.isdigit()
                or not re.fullmatch(r"[0-9a-f]{64}", record.receipt_sha256)):
            raise ValueError("Invalid one-lot evidence identity or receipt")
        receipts[name] = record.receipt_sha256
    context = dict(option_symbol=symbol, source_receipts=receipts)
    if issues:
        return dict(assess_minimum_lot(None), **context, blockers=issues)
    if quote.instrument_id != terms.instrument_id or plan.instrument_id != terms.instrument_id:
        raise ValueError("One-lot evidence refers to different instruments")
    if (terms.underlying not in SYMBOLS or terms.side not in {"CE", "PE"}
            or not symbol.startswith("NSE:" + terms.underlying) or not symbol.endswith(terms.side)
            or type(terms.lot_size) is not int or terms.lot_size <= 0):
        raise ValueError("Invalid option terms for one-lot screening")
    if quote.observed_at.utcoffset() is None or quote.observed_at > quote.available_at:
        raise ValueError("Quote observation must precede or equal its availability")
    if (any(not isinstance(p, Decimal) or not p.is_finite() for p in (quote.bid, quote.ask))
            or not 0 < quote.bid <= quote.ask or type(quote.ask_units) is not int or quote.ask_units < 0):
        raise ValueError("Invalid executable option book")
    if terms.expiry < day:
        issues.append("contract expired")
    # There is no verified quote lifetime. Do not carry the last snapshot forward.
    if quote.observed_at != as_of:
        issues.append("no executable quote at decision time")
    if quote.ask_units < terms.lot_size:
        issues.append("ask depth below one lot")
    if (plan.quote_sha256 != quote.receipt_sha256 or plan.quote_observed_at != quote.observed_at
            or plan.available_at < quote.available_at or type(plan.units) is not int
            or plan.units != terms.lot_size or plan.entry_ask != quote.ask):
        issues.append("exit plan and costs do not cover this quote and lot")
    for name, leg in (("entry", plan.entry_cost), ("stop", plan.stop_cost), ("target", plan.target_cost)):
        if leg is None or leg.charges is None or leg.slippage is None or leg.available_at is None:
            issues.append(name + " charges or slippage missing")
            continue
        if leg.available_at.utcoffset() is None or not re.fullmatch(r"[0-9a-f]{64}", leg.receipt_sha256):
            raise ValueError("Leg costs require a dated, identified receipt")
        if leg.session != day or leg.available_at > plan.available_at:
            issues.append(name + " costs unavailable for this plan at cutoff")
            continue
        receipts[name + " costs"] = leg.receipt_sha256
    if issues:
        return dict(assess_minimum_lot(None), **context, blockers=issues)
    with localcontext(CALCULATION):
        lot = LongLot("BUY " + terms.side, terms.lot_size, quote.ask, plan.stop_bid, plan.target_bid,
                      plan.entry_cost.total(), plan.stop_cost.total(), plan.target_cost.total())
        basis = dict(instrument_id=terms.instrument_id, units=lot.lot_size, entry_ask=str(lot.entry),
                     planned_stop_bid=str(lot.stop), planned_target_bid=str(lot.target),
                     entry_friction_inr=str(lot.entry_friction), stop_friction_inr=str(lot.stop_exit_friction),
                     target_friction_inr=str(lot.target_exit_friction))
        return dict(assess_minimum_lot(lot), **context, priced_basis=basis, blockers=[])


def archived_one_lot(listing_root, symbol, as_of):
    """Inspect the prior dated contract only. No verified executable quote or costs are archived."""
    if as_of.utcoffset() is None or as_of.astimezone(IST).date().isoformat() != DAY:
        raise ValueError("Archived one-lot inspection covers the March 9 development session")
    supported = {"NSE:" + ticker: name for name, ticker in SAMPLES.items()}
    if symbol not in supported:
        raise ValueError("Select a reviewed March 9 research contract")
    try:
        row = _exchange_rows(listing_root, PRIOR_BHAV, PRIOR_SHA256, PRIOR_DAY, {symbol})[symbol]
    except FileNotFoundError:
        return dict(screen_one_lot(symbol, as_of), prior_session_terms=None, prior_terms_status="prior NSE archive missing")
    if (row["TckrSymb"] != supported[symbol] or row["OptnTp"] not in {"CE", "PE"} or not symbol.endswith(row["OptnTp"])
            or not row["FinInstrmId"].isdigit() or int(row["NewBrdLotQty"]) <= 0):
        raise ValueError("Invalid prior-session NSE option terms")
    terms = LotTerms(symbol, row["FinInstrmId"], date.fromisoformat(PRIOR_DAY), None, PRIOR_SHA256, row["TckrSymb"],
                     row["OptnTp"], date.fromisoformat(row["FininstrmActlXpryDt"]), int(row["NewBrdLotQty"]))
    return dict(screen_one_lot(symbol, as_of, terms=terms),
                prior_session_terms=dict(session=terms.session.isoformat(), source_sha256=terms.receipt_sha256,
                                         instrument_id=terms.instrument_id, side=terms.side, lot_size=terms.lot_size,
                                         expiry=terms.expiry.isoformat()), prior_terms_status="prior-session reference only")

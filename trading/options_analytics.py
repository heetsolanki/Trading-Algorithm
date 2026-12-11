"""Options Analytics Engine: Black-Scholes-Merton pricing, IV inversion, Greeks, and chain analysis.

Strictly separates observed market quotes from provider estimates and internal model estimates.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Sequence

from .schedule import trading_days_between


SQRT_2PI = math.sqrt(2.0 * math.pi)
SQRT_2 = math.sqrt(2.0)
TRADING_MINUTES_PER_YEAR = 252.0 * 375.0


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT_2))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT_2PI


def time_to_expiry_years(as_of: datetime, expiry_dt: datetime) -> float:
    """Compute positive time to expiry in calendar years (365-day act/365 convention)."""
    if as_of.utcoffset() is None or expiry_dt.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware")
    seconds = (expiry_dt.astimezone(timezone.utc) - as_of.astimezone(timezone.utc)).total_seconds()
    return max(seconds / (365.0 * 86400.0), 1.0 / (365.0 * 1440.0))


def bsm_price(
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    dividend_yield: float,
    vol: float,
    side: str,
) -> float:
    """Black-Scholes-Merton European option price."""
    if side not in ("CE", "PE"):
        raise ValueError("Option side must be CE or PE")
    if spot <= 0 or strike <= 0 or t_years <= 0 or vol <= 0:
        raise ValueError("Spot, strike, time-to-expiry, and volatility must be positive")
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate - dividend_yield + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    disc_q = math.exp(-dividend_yield * t_years)
    disc_r = math.exp(-rate * t_years)
    if side == "CE":
        return spot * disc_q * _norm_cdf(d1) - strike * disc_r * _norm_cdf(d2)
    return strike * disc_r * _norm_cdf(-d2) - spot * disc_q * _norm_cdf(-d1)


def bsm_greeks(
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    dividend_yield: float,
    vol: float,
    side: str,
) -> dict:
    """Compute BSM theoretical price and Greeks (theta per calendar day, vega per 1% IV move)."""
    if side not in ("CE", "PE"):
        raise ValueError("Option side must be CE or PE")
    if spot <= 0 or strike <= 0 or t_years <= 0 or vol <= 0:
        raise ValueError("Spot, strike, time-to-expiry, and volatility must be positive")
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate - dividend_yield + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    disc_q = math.exp(-dividend_yield * t_years)
    disc_r = math.exp(-rate * t_years)
    pdf_d1 = _norm_pdf(d1)

    gamma = (disc_q * pdf_d1) / (spot * vol * sqrt_t)
    vega_raw = spot * disc_q * pdf_d1 * sqrt_t

    if side == "CE":
        price = spot * disc_q * _norm_cdf(d1) - strike * disc_r * _norm_cdf(d2)
        delta = disc_q * _norm_cdf(d1)
        theta_annual = (
            -(spot * disc_q * pdf_d1 * vol) / (2.0 * sqrt_t)
            - rate * strike * disc_r * _norm_cdf(d2)
            + dividend_yield * spot * disc_q * _norm_cdf(d1)
        )
    else:
        price = strike * disc_r * _norm_cdf(-d2) - spot * disc_q * _norm_cdf(-d1)
        delta = disc_q * (_norm_cdf(d1) - 1.0)
        theta_annual = (
            -(spot * disc_q * pdf_d1 * vol) / (2.0 * sqrt_t)
            + rate * strike * disc_r * _norm_cdf(-d2)
            - dividend_yield * spot * disc_q * _norm_cdf(-d1)
        )

    return {
        "source": "internal_model_estimate",
        "model": "black_scholes_merton_act365",
        "price": round(price, 4),
        "iv": round(vol, 6),
        "delta": round(delta, 6),
        "gamma": round(gamma, 8),
        "theta_per_day": round(theta_annual / 365.0, 4),
        "vega_per_1pct": round(vega_raw * 0.01, 4),
    }


def implied_volatility(
    market_price: float,
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    dividend_yield: float,
    side: str,
    *,
    tol: float = 1e-6,
    max_iter: int = 60,
) -> float | None:
    """Invert BSM price to implied volatility via safeguarded Newton-Raphson + bisection.

    Returns None when price is below discounted intrinsic value or exceeds upper vol bound.
    """
    if market_price <= 0 or spot <= 0 or strike <= 0 or t_years <= 0:
        return None
    disc_q = math.exp(-dividend_yield * t_years)
    disc_r = math.exp(-rate * t_years)
    intrinsic = (
        max(0.0, spot * disc_q - strike * disc_r)
        if side == "CE"
        else max(0.0, strike * disc_r - spot * disc_q)
    )
    if market_price <= intrinsic + 1e-9:
        return None

    low_vol, high_vol = 1e-4, 5.0
    p_low = bsm_price(spot, strike, t_years, rate, dividend_yield, low_vol, side)
    p_high = bsm_price(spot, strike, t_years, rate, dividend_yield, high_vol, side)
    if market_price < p_low or market_price > p_high:
        return None

    vol = 0.20
    sqrt_t = math.sqrt(t_years)
    for _ in range(max_iter):
        price = bsm_price(spot, strike, t_years, rate, dividend_yield, vol, side)
        diff = price - market_price
        if abs(diff) < tol:
            return round(vol, 6)
        if diff < 0:
            low_vol = vol
        else:
            high_vol = vol
        d1 = (math.log(spot / strike) + (rate - dividend_yield + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
        vega = spot * disc_q * _norm_pdf(d1) * sqrt_t
        if vega > 1e-8:
            candidate = vol - diff / vega
            if low_vol < candidate < high_vol:
                vol = candidate
                continue
        vol = 0.5 * (low_vol + high_vol)
    return round(0.5 * (low_vol + high_vol), 6)


def compare_provider_greeks(
    market_price: float,
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    side: str,
    provider_estimates: dict | None = None,
    *,
    dividend_yield: float = 0.0,
) -> dict:
    """Compare internal BSM IV/Greeks with provider-supplied estimates."""
    iv = implied_volatility(market_price, spot, strike, t_years, rate, dividend_yield, side)
    if iv is None:
        return {
            "status": "INSUFFICIENT DATA",
            "reason": "market price outside BSM arbitrage bounds",
            "internal_estimate": None,
            "provider_estimate": provider_estimates,
        }
    internal = bsm_greeks(spot, strike, t_years, rate, dividend_yield, iv, side)
    residuals = None
    if provider_estimates:
        residuals = {}
        if provider_estimates.get("iv") is not None:
            # Provider IV is often in percent (e.g. 14.5) vs decimal (0.145).
            prov_iv = float(provider_estimates["iv"])
            prov_iv_dec = prov_iv / 100.0 if prov_iv > 2.0 else prov_iv
            residuals["iv_diff"] = round(internal["iv"] - prov_iv_dec, 6)
        for g in ("delta", "gamma", "vega"):
            if provider_estimates.get(g) is not None and g in internal:
                residuals[f"{g}_diff"] = round(internal[g] - float(provider_estimates[g]), 6)
    return {
        "status": "OK",
        "internal_estimate": internal,
        "provider_estimate": provider_estimates,
        "residuals": residuals,
    }


def analyze_option_chain(
    contracts: Sequence[dict],
    spot: float,
    expiry_dt: datetime,
    as_of: datetime,
    *,
    rate: float = 0.065,
    dividend_yield: float = 0.0,
    max_spread_pct: float = 0.03,
) -> dict:
    """Analyze a normalized option chain snapshot without fabricating missing quotes/OI.

    Each contract dict may include:
      symbol, strike, side ('CE'|'PE'), ltp, bid, ask, bid_qty, ask_qty, oi, prev_oi, volume, iv
    """
    if spot <= 0:
        raise ValueError("Spot price must be positive")
    if not contracts:
        return {"status": "INSUFFICIENT DATA", "reason": "empty_option_chain", "liquid_contracts": []}

    t_years = time_to_expiry_years(as_of, expiry_dt)
    dte_trading = trading_days_between(as_of.date(), expiry_dt.date())
    is_expiry = as_of.date() == expiry_dt.date()

    strikes = sorted({float(c["strike"]) for c in contracts if c.get("strike") is not None})
    if not strikes:
        return {"status": "INSUFFICIENT DATA", "reason": "no_strikes", "liquid_contracts": []}
    atm_strike = min(strikes, key=lambda k: abs(k - spot))

    by_strike: dict[float, dict[str, dict]] = {}
    total_ce_oi = 0
    total_pe_oi = 0
    total_ce_vol = 0
    total_pe_vol = 0
    ce_oi_change = 0
    pe_oi_change = 0
    liquid_contracts: list[dict] = []
    enriched: list[dict] = []

    for c in contracts:
        strike = float(c["strike"])
        side = c["side"]
        by_strike.setdefault(strike, {})[side] = c

        oi = c.get("oi")
        prev_oi = c.get("prev_oi")
        vol = c.get("volume")
        if oi is not None:
            if side == "CE":
                total_ce_oi += int(oi)
                if prev_oi is not None:
                    ce_oi_change += int(oi) - int(prev_oi)
            else:
                total_pe_oi += int(oi)
                if prev_oi is not None:
                    pe_oi_change += int(oi) - int(prev_oi)
        if vol is not None:
            if side == "CE":
                total_ce_vol += int(vol)
            else:
                total_pe_vol += int(vol)

        bid = c.get("bid")
        ask = c.get("ask")
        ltp = c.get("ltp")
        ref_price = (0.5 * (float(bid) + float(ask))) if (bid and ask and ask >= bid) else (float(ltp) if ltp else None)

        iv_est = None
        greeks_est = None
        if ref_price is not None and ref_price > 0:
            iv_est = implied_volatility(ref_price, spot, strike, t_years, rate, dividend_yield, side)
            if iv_est is not None:
                greeks_est = bsm_greeks(spot, strike, t_years, rate, dividend_yield, iv_est, side)

        spread_pct = None
        has_valid_quote = bool(bid is not None and ask is not None and 0 < float(bid) <= float(ask))
        if has_valid_quote:
            mid = 0.5 * (float(bid) + float(ask))
            spread_pct = (float(ask) - float(bid)) / mid if mid > 0 else 1.0

        item = {
            **c,
            "strike": strike,
            "spread_pct": round(spread_pct, 6) if spread_pct is not None else None,
            "has_executable_quote": has_valid_quote,
            "internal_iv": iv_est,
            "internal_greeks": greeks_est,
        }
        enriched.append(item)
        if has_valid_quote and spread_pct is not None and spread_pct <= max_spread_pct and int(c.get("ask_qty") or 0) > 0:
            liquid_contracts.append(item)

    atm_ce = by_strike.get(atm_strike, {}).get("CE")
    atm_pe = by_strike.get(atm_strike, {}).get("PE")
    atm_straddle = None
    implied_move_pct = None
    if atm_ce and atm_pe:
        ce_p = atm_ce.get("ltp") or (0.5 * (atm_ce["bid"] + atm_ce["ask"]) if atm_ce.get("bid") and atm_ce.get("ask") else None)
        pe_p = atm_pe.get("ltp") or (0.5 * (atm_pe["bid"] + atm_pe["ask"]) if atm_pe.get("bid") and atm_pe.get("ask") else None)
        if ce_p is not None and pe_p is not None:
            atm_straddle = round(float(ce_p) + float(pe_p), 2)
            implied_move_pct = round(atm_straddle / spot, 6)

    # IV skew: average OTM PE IV minus OTM CE IV (when internal IVs exist).
    otm_pe_ivs = [x["internal_iv"] for x in enriched if x["side"] == "PE" and x["strike"] < atm_strike and x["internal_iv"]]
    otm_ce_ivs = [x["internal_iv"] for x in enriched if x["side"] == "CE" and x["strike"] > atm_strike and x["internal_iv"]]
    iv_skew = None
    if otm_pe_ivs and otm_ce_ivs:
        iv_skew = round((sum(otm_pe_ivs) / len(otm_pe_ivs)) - (sum(otm_ce_ivs) / len(otm_ce_ivs)), 6)

    pcr_oi = round(total_pe_oi / total_ce_oi, 4) if total_ce_oi > 0 else None
    pcr_vol = round(total_pe_vol / total_ce_vol, 4) if total_ce_vol > 0 else None

    max_ce_oi_strike = max(
        ((s, d["CE"].get("oi") or 0) for s, d in by_strike.items() if "CE" in d),
        key=lambda x: x[1],
        default=(None, 0),
    )[0]
    max_pe_oi_strike = max(
        ((s, d["PE"].get("oi") or 0) for s, d in by_strike.items() if "PE" in d),
        key=lambda x: x[1],
        default=(None, 0),
    )[0]

    return {
        "status": "OK",
        "as_of_utc": as_of.astimezone(timezone.utc).isoformat(),
        "expiry_utc": expiry_dt.astimezone(timezone.utc).isoformat(),
        "is_expiry_day": is_expiry,
        "trading_days_to_expiry": dte_trading,
        "spot": spot,
        "atm_strike": atm_strike,
        "atm_straddle_price": atm_straddle,
        "implied_move_pct": implied_move_pct,
        "pcr_oi": pcr_oi,
        "pcr_volume": pcr_vol,
        "ce_oi_change": ce_oi_change,
        "pe_oi_change": pe_oi_change,
        "max_ce_oi_strike": max_ce_oi_strike,
        "max_pe_oi_strike": max_pe_oi_strike,
        "iv_skew_otm_pe_minus_ce": iv_skew,
        "total_contracts": len(enriched),
        "liquid_contract_count": len(liquid_contracts),
        "liquid_contracts": liquid_contracts,
        "contracts": enriched,
    }

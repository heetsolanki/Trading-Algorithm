"""Central Opportunity Scoring, Strike Selection, and Decision Explainability Engine."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from typing import Sequence

from .archive import json_digest
from .costs import CostSchedule, DEFAULT_COST_SCHEDULE, build_costed_long_lot
from .history import SYMBOLS
from .option_confirmation import confirm
from .policy import APPROVED_POLICY, OPTION_TICK as TICK, assess_long_position
from .schedule import market_phase
from .strategies import Strategy, StrategySignal


LOT_SIZES = {"NIFTY": 65, "BANKNIFTY": 30}


def _round_tick(value: float) -> Decimal:
    d = Decimal(str(max(value, 0.05)))
    ticks = (d / TICK).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
    return max(TICK, ticks * TICK)


def _select_strikes_for_signal(
    signal: StrategySignal,
    chain_contracts: Sequence[dict],
    spot: float,
    *,
    lot_size: int,
    max_spread_pct: float = 0.03,
    cost_schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
    limits=None,
) -> tuple[list[dict], list[dict]]:
    """Filter liquid contracts matching the signal side and screen each against the configured one-lot risk policy."""
    eligible: list[dict] = []
    rejected: list[dict] = []

    matching = [
        c for c in chain_contracts
        if c.get("side") == signal.option_side and c.get("strike") is not None
    ]
    # Prefer strikes near ATM (within +/- 3% of spot).
    matching.sort(key=lambda c: abs(float(c["strike"]) - spot))

    for c in matching[:12]:
        sym = c.get("symbol", f"{signal.underlying}:{c.get('strike')}{signal.option_side}")
        bid = c.get("bid")
        ask = c.get("ask")
        ask_qty = int(c.get("ask_qty") or 0)
        c_lot = c.get("lot_size", lot_size)
        if type(c_lot) is not int or c_lot <= 0:
            rejected.append(dict(symbol=sym, reason="invalid_lot_size"))
            continue

        if bid is None or ask is None or float(bid) <= 0 or float(ask) < float(bid):
            rejected.append({"symbol": sym, "reason": "missing_or_crossed_executable_quote"})
            continue
        mid = 0.5 * (float(bid) + float(ask))
        spread_pct = (float(ask) - float(bid)) / mid if mid > 0 else 1.0
        if spread_pct > max_spread_pct:
            rejected.append({"symbol": sym, "reason": f"spread_too_wide ({spread_pct:.2%})"})
            continue
        if ask_qty < c_lot:
            rejected.append({"symbol": sym, "reason": f"insufficient_ask_depth ({ask_qty} < {c_lot})"})
            continue

        if (Decimal(str(ask)) % TICK or Decimal(str(bid)) % TICK
                or Decimal(str(ask)) <= TICK):
            rejected.append(dict(symbol=sym, reason="invalid_lot_or_tick"))
            continue
        entry_ask = _round_tick(float(ask))
        stop_bid = _round_tick(float(bid) * (1.0 - signal.stop_loss_pct))
        if stop_bid >= entry_ask:
            stop_bid = max(TICK, entry_ask - TICK)
        risk_pts = entry_ask - stop_bid
        target_bid = _round_tick(float(entry_ask) + float(risk_pts) * max(signal.target_rr, 2.2))

        lot, cost_breakdown = build_costed_long_lot(
            option_type=signal.option_side,
            lot_size=c_lot,
            lots=1,
            entry_price=entry_ask,
            stop_price=stop_bid,
            target_price=target_bid,
            bid=Decimal(str(bid)),
            ask=Decimal(str(ask)),
            schedule=cost_schedule,
        )
        screen = assess_long_position(lot, 1, limits=limits)
        if screen["status"] != "WITHIN LOT LIMITS":
            rejected.append({
                "symbol": sym,
                "strike": c["strike"],
                "reason": "risk_policy_rejected",
                "checks": screen["checks"],
                "planned_loss_inr": screen["planned_loss_inr"],
                "net_reward_inr": screen["net_reward_inr"],
            })
            continue

        liquidity_score = max(0.0, min(1.0, 1.0 - (spread_pct / max_spread_pct)))
        moneyness = abs(float(c["strike"]) - spot) / spot if spot > 0 else 0.0
        strike_fit = max(0.0, 1.0 - moneyness / 0.02)

        planned_loss = Decimal(screen["planned_loss_inr"])
        net_reward = Decimal(screen["net_reward_inr"])
        net_rr = float(net_reward / planned_loss) if planned_loss > 0 else 0.0

        eligible.append({
            "symbol": sym,
            "premium_samples": c.get("premium_samples", []),
            "instrument_token": c.get("instrument_token"),
            "underlying": signal.underlying,
            "side": signal.option_side,
            "strike": float(c["strike"]),
            "expiry": c.get("expiry"),
            "lot_size": c_lot,
            "lots": 1,
            "bid": float(bid),
            "ask": float(ask),
            "spread_pct": round(spread_pct, 6),
            "ask_qty": ask_qty,
            "entry_ask": str(entry_ask),
            "stop_bid": str(stop_bid),
            "target_bid": str(target_bid),
            "lot": lot,
            "risk_screen": screen,
            "cost_breakdown": cost_breakdown,
            "net_reward_to_risk": round(net_rr, 3),
            "liquidity_score": round(liquidity_score, 4),
            "strike_fit": round(strike_fit, 4),
        })

    return eligible, rejected


def score_opportunities(
    *,
    as_of: datetime,
    intel: dict,
    strategies: Sequence[Strategy],
    option_chains: dict[str, dict] | None = None,
    portfolio_state: dict | None = None,
    lot_sizes: dict[str, int] | None = None,
    max_uncertainty: float = 0.60,
    min_opportunity_score: float = 0.50,
    cost_schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
) -> dict:
    """Evaluate all eligible strategies across NIFTY and BANKNIFTY and pick at most one trade.

    Always returns a full explainable decision record (Section 20) even when decision == 'NO TRADE'.
    """
    if as_of.utcoffset() is None:
        raise ValueError("Opportunity scoring requires timezone-aware timestamp")
    as_of_utc = as_of.astimezone(timezone.utc)
    phase_info = market_phase(as_of_utc)
    lots_map = lot_sizes or LOT_SIZES

    blockers: list[str] = []
    if not phase_info["entries_window_open"]:
        blockers.append(f"entries_closed ({phase_info['phase']})")
    if intel.get("halt_entries"):
        blockers.append("market_shock_halt")
    if not strategies:
        blockers.append("no_eligible_strategies")

    # Check portfolio-level gates if provided.
    if portfolio_state is not None:
        if portfolio_state.get("uncertain"):
            blockers.append("portfolio_state_uncertain")
        if portfolio_state.get("daily_stop"):
            blockers.append("daily_loss_limit_reached")
        if portfolio_state.get("intervention_required"):
            blockers.append("drawdown_intervention_required")
        snap = portfolio_state.get("latest_snapshot") or {}
        if snap.get("open_positions", 0) >= APPROVED_POLICY.max_open_positions:
            blockers.append("max_open_positions_reached")
        if snap.get("completed_today", 0) >= APPROVED_POLICY.max_completed_trades_per_day:
            blockers.append("max_daily_trades_reached")

    confirmations = []
    eligible_options = 0
    signals_considered: list[dict] = []
    scored_candidates: list[dict] = []
    rejected_alternatives: list[dict] = []

    if not blockers:
        for strat in strategies:
            for underlying in ("NIFTY", "BANKNIFTY"):
                sig = strat.evaluate(intel, underlying)
                if sig is None:
                    continue
                idx_view = intel["indices"][SYMBOLS[underlying]]
                uncertainty = float(idx_view.get("uncertainty", 1.0))
                signals_considered.append({
                    "strategy_id": sig.strategy_id,
                    "strategy_version": sig.strategy_version,
                    "underlying": underlying,
                    "side": sig.option_side,
                    "confidence": sig.confidence,
                    "uncertainty": uncertainty,
                    "regime": sig.regime,
                    "rationale": sig.rationale,
                    "features": sig.features,
                    "parameters": getattr(strat, "parameters", {}),
                })
                if uncertainty > max_uncertainty:
                    rejected_alternatives.append({
                        "strategy_id": sig.strategy_id,
                        "underlying": underlying,
                        "reason": f"uncertainty_too_high ({uncertainty:.2f} > {max_uncertainty:.2f})",
                    })
                    continue

                chain = (option_chains or {}).get(underlying)
                if not chain or not chain.get("contracts") or chain.get("is_proxy"):
                    rejected_alternatives.append({
                        "strategy_id": sig.strategy_id,
                        "underlying": underlying,
                        "reason": "missing_verified_option_chain",
                    })
                    continue

                spot = idx_view.get("latest_close")
                if not spot:
                    rejected_alternatives.append({
                        "strategy_id": sig.strategy_id,
                        "underlying": underlying,
                        "reason": "missing_underlying_spot",
                    })
                    continue

                eligible_strikes, rej_strikes = _select_strikes_for_signal(
                    sig,
                    chain["contracts"],
                    spot,
                    lot_size=lots_map[underlying],
                    cost_schedule=cost_schedule,
                    limits=(portfolio_state or {}).get("limits"),
                )
                eligible_options += len(eligible_strikes)
                rejected_alternatives.extend(dict(r, strategy_id=sig.strategy_id) for r in rej_strikes)

                for opt in eligible_strikes:
                    if getattr(strat, "confirmation", None):
                        confirmation = confirm(strat.confirmation, opt["premium_samples"], strat.parameters)
                        confirmations.append(dict(strategy_id=sig.strategy_id, symbol=opt["symbol"], **confirmation))
                        if not confirmation["passed"]:
                            rejected_alternatives.append(dict(strategy_id=sig.strategy_id, symbol=opt["symbol"],
                                                              reason=confirmation["reason"], confirmation=confirmation))
                            continue
                        opt["confirmation"] = confirmation
                    rr_norm = min(1.0, opt["net_reward_to_risk"] / 4.0)
                    opp_score = (
                        0.35 * sig.confidence
                        + 0.25 * (1.0 - uncertainty)
                        + 0.20 * opt["liquidity_score"]
                        + 0.10 * opt["strike_fit"]
                        + 0.10 * rr_norm
                    )
                    if opp_score < min_opportunity_score:
                        rejected_alternatives.append({
                            "strategy_id": sig.strategy_id,
                            "symbol": opt["symbol"],
                            "score": round(opp_score, 4),
                            "reason": "below_min_opportunity_score",
                        })
                        continue
                    scored_candidates.append({
                        "score": round(opp_score, 4),
                        "signal": sig,
                        "option": opt,
                        "uncertainty": uncertainty,
                        "spot": spot,
                    })

    scored_candidates.sort(key=lambda item: (-item["score"], item["signal"].strategy_id, item["option"]["symbol"]))
    selected = scored_candidates[0] if scored_candidates else None

    for alt in scored_candidates[1:]:
        rejected_alternatives.append({
            "strategy_id": alt["signal"].strategy_id,
            "symbol": alt["option"]["symbol"],
            "score": alt["score"],
            "reason": ("stable_identity_tiebreak" if alt["score"] == selected["score"]
                       else "outscored_by_stronger_opportunity"),
        })

    if selected is None:
        if not blockers and not signals_considered:
            blockers.append("no_strategy_signals")
        elif not blockers and not scored_candidates:
            blockers.append("no_risk_and_liquidity_qualified_option")

    decision_payload = {
        "as_of_utc": as_of_utc.isoformat(),
        "market_phase": phase_info,
        "decision": "TRADE CANDIDATE" if selected else "NO TRADE",
        "blockers": blockers,
        "market_conditions": {
            "nifty_regime": intel["indices"]["NSE:NIFTY50-INDEX"]["regime"].get("primary_regime"),
            "banknifty_regime": intel["indices"]["NSE:NIFTYBANK-INDEX"]["regime"].get("primary_regime"),
            "nifty_uncertainty": intel["indices"]["NSE:NIFTY50-INDEX"].get("uncertainty"),
            "banknifty_uncertainty": intel["indices"]["NSE:NIFTYBANK-INDEX"].get("uncertainty"),
            "cross_index_divergence": intel.get("cross_index", {}).get("divergence"),
            "halt_entries": intel.get("halt_entries"),
        },
        "signals_considered": signals_considered,
        "eligible_options": eligible_options,
        "confirmations": confirmations,
        "selected_opportunity": (
            {
                "selection_rule": "highest score, then strategy ID and option symbol ascending",
                "confirmation": selected["option"].get("confirmation"),
                "opportunity_score": selected["score"],
                "strategy_id": selected["signal"].strategy_id,
                "strategy_version": selected["signal"].strategy_version,
                "underlying": selected["signal"].underlying,
                "option_symbol": selected["option"]["symbol"],
                "instrument_token": selected["option"]["instrument_token"],
                "side": selected["option"]["side"],
                "strike": selected["option"]["strike"],
                "expiry": selected["option"]["expiry"],
                "lots": selected["option"]["lots"],
                "lot_size": selected["option"]["lot_size"],
                "bid": selected["option"]["bid"],
                "ask_qty": selected["option"]["ask_qty"],
                "gross_target_rr": max(selected["signal"].target_rr, 2.2),
                "risk_screen": selected["option"]["risk_screen"],
                "entry_ask": selected["option"]["entry_ask"],
                "stop_bid": selected["option"]["stop_bid"],
                "target_bid": selected["option"]["target_bid"],
                "net_reward_to_risk": selected["option"]["net_reward_to_risk"],
                "planned_loss_inr": selected["option"]["risk_screen"]["planned_loss_inr"],
                "capital_required_inr": selected["option"]["risk_screen"]["capital_required_inr"],
                "confidence": selected["signal"].confidence,
                "uncertainty": selected["uncertainty"],
                "rationale": selected["signal"].rationale,
                "features": selected["signal"].features,
                "cost_breakdown": selected["option"]["cost_breakdown"],
            }
            if selected
            else None
        ),
        "rejected_alternatives": rejected_alternatives,
    }
    return {
        **decision_payload,
        "decision_sha256": json_digest(decision_payload),
        "_selected_lot": selected["option"]["lot"] if selected else None,
    }

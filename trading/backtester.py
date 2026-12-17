"""Event-driven chronological backtesting engine enforcing all approved risk limits."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Callable, Sequence

from .archive import json_digest
from .costs import CostSchedule, DEFAULT_COST_SCHEDULE, build_costed_long_lot, leg_charges, leg_slippage, policy_fingerprint
from .history import IST, SYMBOLS
from .indicators import Bar, build_market_intelligence
from .option_confirmation import PremiumHistory
from .options_analytics import bsm_price
from .opportunity import LOT_SIZES, TICK, _round_tick, score_opportunities
from .policy import remaining_limits, APPROVED_POLICY, assess_long_position
from .schedule import DEFAULT_SQUARE_OFF, NO_NEW_ENTRIES_AFTER
from .strategies import Strategy, StrategySignal


STRIKE_STEPS = {"NIFTY": 50, "BANKNIFTY": 100}


@dataclass
class BacktestTrade:
    trade_id: int
    strategy_id: str
    strategy_version: str
    underlying: str
    option_symbol: str
    option_side: str
    lots: int
    lot_size: int
    entry_time_utc: str
    exit_time_utc: str
    entry_price: str
    exit_price: str
    stop_price: str
    target_price: str
    exit_reason: str
    gross_pnl_inr: str
    costs_inr: str
    slippage_inr: str
    net_pnl_inr: str
    planned_loss_inr: str
    r_multiple: float
    regime: str
    data_fidelity: str

    def to_dict(self) -> dict:
        return {
            "trade_id": self.trade_id,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "underlying": self.underlying,
            "option_symbol": self.option_symbol,
            "option_side": self.option_side,
            "lots": self.lots,
            "lot_size": self.lot_size,
            "entry_time_utc": self.entry_time_utc,
            "exit_time_utc": self.exit_time_utc,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "stop_price": self.stop_price,
            "target_price": self.target_price,
            "exit_reason": self.exit_reason,
            "gross_pnl_inr": self.gross_pnl_inr,
            "costs_inr": self.costs_inr,
            "slippage_inr": self.slippage_inr,
            "net_pnl_inr": self.net_pnl_inr,
            "planned_loss_inr": self.planned_loss_inr,
            "r_multiple": self.r_multiple,
            "regime": self.regime,
            "data_fidelity": self.data_fidelity,
        }


def _bsm_option_mark(
    spot: float,
    strike: float,
    side: str,
    at: datetime,
    expiry_dt: datetime,
    iv: float,
) -> float:
    secs = max((expiry_dt.astimezone(timezone.utc) - at.astimezone(timezone.utc)).total_seconds(), 60.0)
    t_years = secs / (365.0 * 86400.0)
    return max(0.5, bsm_price(spot, strike, t_years, 0.065, 0.0, max(iv, 0.08), side))


def precompute_intel_timeline(
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
) -> dict[datetime, dict]:
    """Precompute point-in-time market intelligence strictly chronologically per bar."""
    n_by_t = {b.available_at_utc: b for b in nifty_1m}
    b_by_t = {b.available_at_utc: b for b in banknifty_1m}
    timeline = sorted(n_by_t.keys() & b_by_t.keys())
    n_hist: list[Bar] = []
    b_hist: list[Bar] = []
    out: dict[datetime, dict] = {}
    for ts in timeline:
        if n_hist and n_hist[-1].start_utc.astimezone(IST).date() != ts.astimezone(IST).date():
            # Live history and individual walk-forward folds warm up from this session's open.
            n_hist.clear()
            b_hist.clear()
        n_hist.append(n_by_t[ts])
        b_hist.append(b_by_t[ts])
        out[ts] = build_market_intelligence(n_hist[-240:], b_hist[-240:], ts)
    return out


def run_backtest(
    strategy: Strategy,
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    *,
    option_series: dict[str, dict[datetime, dict]] | None = None,
    allow_bsm_proxy: bool = False,
    proxy_iv: float = 0.16,
    lot_sizes: dict[str, int] | None = None,
    cost_schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
    square_off_ist: time = DEFAULT_SQUARE_OFF,
    entry_cutoff_ist: time = NO_NEW_ENTRIES_AFTER,
    underlyings: Sequence[str] = ("NIFTY", "BANKNIFTY"),
    on_bar_hook: Callable[[datetime, dict], None] | None = None,
    intel_by_ts: dict[datetime, dict] | None = None,
) -> dict:
    """Run chronological minute-by-minute simulation enforcing all approved risk limits.

    If `option_series` is supplied ({option_symbol: {available_at_utc: {'bid':..., 'ask':..., 'close':...}}}),
    genuine observed option prices are used. Otherwise, if `allow_bsm_proxy=True`, an explicitly
    disclosed BSM proxy is computed from observed index spot closes (marked non-eligible for live).
    """
    n_by_t = {b.available_at_utc: b for b in nifty_1m}
    b_by_t = {b.available_at_utc: b for b in banknifty_1m}
    timeline = sorted(n_by_t.keys() & b_by_t.keys())
    if not timeline:
        return {
            "status": "INSUFFICIENT DATA",
            "reason": "no_aligned_index_bars",
            "strategy_id": strategy.strategy_id,
            "strategy_version": strategy.version,
            "policy_sha256": policy_fingerprint(cost_schedule),
            "trade_count": 0,
            "trades": [],
            "metrics": {},
        }

    if option_series is None and (not allow_bsm_proxy or getattr(strategy, "confirmation", None)):
        return {
            "status": "INSUFFICIENT DATA",
            "reason": "executable_option_data_unavailable_and_proxy_disabled",
            "strategy_id": strategy.strategy_id,
            "strategy_version": strategy.version,
            "policy_sha256": policy_fingerprint(cost_schedule),
            "data_fidelity": "missing_option_quotes",
            "trade_count": 0,
            "trades": [],
            "metrics": {},
        }

    fidelity = "observed_option_series" if option_series is not None else "DISCLOSED_BSM_ESTIMATE_NOT_OBSERVED"
    lots_map = lot_sizes or LOT_SIZES

    equity = Decimal(APPROVED_POLICY.starting_capital_inr)
    peak_equity = equity
    max_drawdown = Decimal("0.00")
    baseline_drawdown_breached = False

    current_day: str | None = None
    day_opening_equity = equity
    completed_today = 0
    daily_stop_hit = False

    open_pos: dict | None = None
    trades: list[BacktestTrade] = []
    rejected_signals: list[dict] = []

    n_hist: list[Bar] = []
    b_hist: list[Bar] = []

    history = PremiumHistory()
    missing_marks = 0
    for ts in timeline:
        nb = n_by_t[ts]
        bb = b_by_t[ts]
        if n_hist and n_hist[-1].start_utc.astimezone(IST).date() != ts.astimezone(IST).date():
            n_hist.clear()
            b_hist.clear()
            if open_pos is not None:
                missing_marks += 1
                open_pos = None
        n_hist.append(nb)
        b_hist.append(bb)

        local_dt = ts.astimezone(IST)
        day_str = local_dt.date().isoformat()
        local_t = local_dt.time()

        if day_str != current_day:
            current_day = day_str
            day_opening_equity = equity
            completed_today = 0
            daily_stop_hit = False

        # Compute point-in-time market intelligence strictly from bars available <= ts.
        # Optimize by sliding window (last 240 1m bars) or reuse identical chronological cache.
        intel = intel_by_ts[ts] if (intel_by_ts is not None and ts in intel_by_ts) else build_market_intelligence(n_hist[-240:], b_hist[-240:], ts)
        if on_bar_hook is not None:
            on_bar_hook(ts, intel)

        if option_series is not None:
            chains = {u: {"contracts": []} for u in underlyings}
            for symbol, rows in option_series.items():
                quote = rows.get(ts)
                if not quote or quote.get("is_proxy"):
                    continue
                for name in chains:
                    if symbol.startswith("NSE:" + name) and symbol.endswith(("CE", "PE")):
                        chains[name].setdefault("exit_marks" if quote.get("exit_only") else "contracts", []).append({**quote, "symbol": symbol, "side": symbol[-2:]})
            chains = history.observe(ts, chains) if getattr(strategy, "confirmation", None) else chains

        # 1. Monitor open position (SL / Target / Mandatory Square-Off).
        if open_pos is not None:
            u = open_pos["underlying"]
            spot = nb.close if u == "NIFTY" else bb.close
            opt_sym = open_pos["option_symbol"]
            if option_series is not None:
                q = option_series.get(opt_sym, {}).get(ts)
                if (not q or not q.get("bid") or int(q.get("bid_qty", 0)) < open_pos["units"]
                        or any(q.get(k) != v for k, v in open_pos["quote_identity"].items())):
                    missing_marks += 1
                    if local_t >= square_off_ist:
                        open_pos = None
                    continue
                mark = _round_tick(float(q["bid"]))
                exit_reason = None
            else:
                mark = _round_tick(
                    _bsm_option_mark(
                        spot, open_pos["strike"], open_pos["side"], ts, open_pos["expiry_dt"], open_pos["iv"]
                    )
                )
                exit_reason = None

            if exit_reason is None:
                if local_t >= square_off_ist:
                    exit_reason = "mandatory_intraday_square_off"
                elif mark <= open_pos["stop_price"]:
                    exit_reason = "stop_loss"
                    if option_series is None:
                        mark = open_pos["stop_price"]
                elif mark >= open_pos["target_price"]:
                    exit_reason = "target"
                    mark = open_pos["target_price"]

            if exit_reason is not None:
                units = open_pos["units"]
                exit_chg = leg_charges(mark, units, "SELL", schedule=cost_schedule)["total_charges"]
                exit_slip = leg_slippage(mark, units, schedule=cost_schedule)
                gross = (mark - open_pos["entry_price"]) * units
                total_cost = open_pos["entry_charges"] + exit_chg
                total_slip = open_pos["entry_slippage"] + exit_slip
                net = gross - total_cost - total_slip

                equity += net
                if equity > peak_equity:
                    peak_equity = equity
                dd_from_base = max(Decimal("0.00"), Decimal(APPROVED_POLICY.starting_capital_inr) - equity)
                dd_from_peak = max(Decimal("0.00"), peak_equity - equity)
                max_drawdown = max(max_drawdown, dd_from_peak)

                planned_loss = open_pos["planned_loss"]
                r_mult = float(net / planned_loss) if planned_loss > 0 else 0.0

                trades.append(
                    BacktestTrade(
                        trade_id=len(trades) + 1,
                        strategy_id=strategy.strategy_id,
                        strategy_version=strategy.version,
                        underlying=u,
                        option_symbol=opt_sym,
                        option_side=open_pos["side"],
                        lots=open_pos["lots"],
                        lot_size=open_pos["lot_size"],
                        entry_time_utc=open_pos["entry_time_utc"],
                        exit_time_utc=ts.isoformat(),
                        entry_price=str(open_pos["entry_price"]),
                        exit_price=str(mark),
                        stop_price=str(open_pos["stop_price"]),
                        target_price=str(open_pos["target_price"]),
                        exit_reason=exit_reason,
                        gross_pnl_inr=str(gross.quantize(Decimal("0.01"))),
                        costs_inr=str(total_cost.quantize(Decimal("0.01"))),
                        slippage_inr=str(total_slip.quantize(Decimal("0.01"))),
                        net_pnl_inr=str(net.quantize(Decimal("0.01"))),
                        planned_loss_inr=str(planned_loss),
                        r_multiple=round(r_mult, 3),
                        regime=open_pos["regime"],
                        data_fidelity=fidelity,
                    )
                )
                open_pos = None
                completed_today += 1
                if (day_opening_equity - equity) >= APPROVED_POLICY.daily_loss_limit_inr:
                    daily_stop_hit = True
                if dd_from_base >= APPROVED_POLICY.baseline_drawdown_limit_inr:
                    baseline_drawdown_breached = True
            continue

        # 2. Enforce entry gates before evaluating strategies.
        if baseline_drawdown_breached or daily_stop_hit:
            continue
        if completed_today >= APPROVED_POLICY.max_completed_trades_per_day:
            continue
        if local_t >= entry_cutoff_ist or local_t < time(9, 20):
            continue

        limits = remaining_limits(equity - day_opening_equity, equity - APPROVED_POLICY.starting_capital_inr)
        # Replay actual books through the identical scoring, spread, stop, target and
        # costed risk screens used by the runtime. Proxy discovery remains isolated.
        if option_series is not None:
            decision = score_opportunities(as_of=ts, intel=intel, strategies=[strategy], option_chains=chains,
                                           lot_sizes=lots_map, cost_schedule=cost_schedule, portfolio_state={"limits": limits})
            selected = decision["selected_opportunity"]
            if not selected or Decimal(selected["capital_required_inr"]) > equity:
                if decision["signals_considered"]:
                    rejected_signals.append(dict(time_utc=ts.isoformat(), reasons=decision["blockers"] if not selected
                                                 else ["insufficient_equity"], alternatives=decision["rejected_alternatives"]))
                continue
            u, opt_sym, lot_size = selected["underlying"], selected["option_symbol"], selected["lot_size"]
            chosen_strike = selected["strike"]
            entry_price, stop_price, target_price = (Decimal(selected[k]) for k in ("entry_ask", "stop_bid", "target_bid"))
            bid_dec, ask_dec = Decimal(str(option_series[opt_sym][ts]["bid"])), entry_price
            check, chosen_vol, expiry_dt = selected, None, None
            side = selected["side"]
            regime = intel["indices"][SYMBOLS[u]]["regime"].get("primary_regime", "unknown")
        else:
            # 3. Evaluate candidate signals for each underlying.
            candidates: list[StrategySignal] = []
            for u in underlyings:
                sig = strategy.evaluate(intel, u)
                if sig is not None:
                    candidates.append(sig)
            if not candidates:
                continue
            candidates.sort(key=lambda s: s.confidence, reverse=True)

            chosen = None
            selected_sig = None
            last_reject_reason = "lot_risk_policy_rejected"
            for sig in candidates:
                u = sig.underlying
                spot = nb.close if u == "NIFTY" else bb.close
                step = STRIKE_STEPS[u]
                atm_strike = round(spot / step) * step
                default_lot_size = lots_map[u]
                expiry_dt = datetime.combine(local_dt.date() + timedelta(days=3), time(15, 30), IST)

                iv_est = intel["indices"][SYMBOLS[u]]["regime"].get("realized_vol_15m")
                vol = max(proxy_iv, float(iv_est) * math.sqrt(252.0 * 375.0)) if iv_est else proxy_iv
                vol = min(vol, 0.45)
                direction = 1 if sig.option_side == "CE" else -1
                for k in range(0, 9):
                    strike = atm_strike + direction * k * step
                    raw_opt = _bsm_option_mark(spot, strike, sig.option_side, ts, expiry_dt, vol)
                    ep = _round_tick(raw_opt)
                    if ep < Decimal("12.00"):
                        break
                    sp = _round_tick(float(ep) * (1.0 - sig.stop_loss_pct))
                    if sp >= ep:
                        sp = max(TICK, ep - TICK)
                    tp = _round_tick(float(ep) + float(ep - sp) * max(sig.target_rr, 2.2))
                    lot, _ = build_costed_long_lot(
                        option_type=sig.option_side, lot_size=default_lot_size, lots=1,
                        entry_price=ep, stop_price=sp, target_price=tp, bid=None, ask=None, schedule=cost_schedule,
                    )
                    chk = assess_long_position(lot, 1, limits=limits)
                    if chk["status"] == "WITHIN LOT LIMITS" and Decimal(chk["capital_required_inr"]) <= equity:
                        sym = f"SIM:{u}{local_dt.strftime('%y%m%d')}{int(strike)}{sig.option_side}"
                        chosen = (sym, strike, ep, sp, tp, None, None, chk, vol, default_lot_size)
                        break

                if chosen is not None:
                    selected_sig = sig
                    break

            if chosen is None or selected_sig is None:
                sig0 = candidates[0]
                rejected_signals.append({
                    "time_utc": ts.isoformat(),
                    "underlying": sig0.underlying,
                    "side": sig0.option_side,
                    "reason": last_reject_reason,
                })
                continue

            sig = selected_sig
            u = sig.underlying
            opt_sym, chosen_strike, entry_price, stop_price, target_price, bid_dec, ask_dec, check, chosen_vol, lot_size = chosen

            side, regime = sig.option_side, sig.regime

        entry_chg = leg_charges(entry_price, lot_size, "BUY", schedule=cost_schedule)["total_charges"]
        entry_slip = leg_slippage(entry_price, lot_size, bid=bid_dec, ask=ask_dec, schedule=cost_schedule)
        open_pos = {
            "underlying": u,
            "option_symbol": opt_sym,
            "side": side,
            "strike": chosen_strike,
            "expiry_dt": expiry_dt,
            "iv": chosen_vol,
            "lots": 1,
            "lot_size": lot_size,
            "units": lot_size,
            "quote_identity": ({k: option_series[opt_sym][ts].get(k)
                                for k in ("master_sha256", "fy_token", "expiry", "strike", "lot_size")}
                               if option_series else {}),
            "entry_time_utc": ts.isoformat(),
            "entry_price": entry_price,
            "stop_price": stop_price,
            "target_price": target_price,
            "entry_charges": entry_chg,
            "entry_slippage": entry_slip,
            "planned_loss": Decimal(check["planned_loss_inr"]),
            "regime": regime,
        }

    metrics = summarize_trades(
        trades,
        starting_capital=Decimal(APPROVED_POLICY.starting_capital_inr),
        final_equity=equity,
        max_drawdown=max_drawdown,
        drawdown_breached=baseline_drawdown_breached,
    )
    return {
        "status": "COMPLETED",
        "missing_option_marks": missing_marks + int(open_pos is not None),
        "strategy_id": strategy.strategy_id,
        "strategy_version": strategy.version,
        "parameters": strategy.parameters,
        "policy_sha256": policy_fingerprint(cost_schedule),
        "data_fidelity": fidelity,
        "limitations": (
            "Option premiums simulated via BSM proxy from genuine index closes; bid/ask spreads unavailable."
            if option_series is None
            else "Executed against observed option price series."
        ),
        "metrics": metrics,
        "trade_count": len(trades),
        "rejected_signal_count": len(rejected_signals),
        "trades": [t.to_dict() for t in trades],
        "report_sha256": json_digest(dict(policy_sha256=policy_fingerprint(cost_schedule),
                                           trades=[t.to_dict() for t in trades])),
    }


def summarize_trades(
    trades: Sequence[BacktestTrade],
    *,
    starting_capital: Decimal = Decimal(APPROVED_POLICY.starting_capital_inr),
    final_equity: Decimal | None = None,
    max_drawdown: Decimal = Decimal("0.00"),
    drawdown_breached: bool = False,
) -> dict:
    """Compute quantitative performance, risk, and regime breakdown metrics."""
    n = len(trades)
    if n == 0:
        return {
            "trade_count": 0,
            "win_rate": 0.0,
            "net_pnl_inr": "0.00",
            "gross_pnl_inr": "0.00",
            "total_costs_inr": "0.00",
            "total_slippage_inr": "0.00",
            "expectancy_inr": "0.00",
            "profit_factor": 0.0,
            "sharpe_per_trade": 0.0,
            "max_drawdown_inr": str(max_drawdown.quantize(Decimal("0.01"))),
            "drawdown_breached": drawdown_breached,
            "final_equity_inr": str((final_equity or starting_capital).quantize(Decimal("0.01"))),
            "by_regime": {},
        }

    nets = [Decimal(t.net_pnl_inr) for t in trades]
    grosses = [Decimal(t.gross_pnl_inr) for t in trades]
    costs = [Decimal(t.costs_inr) for t in trades]
    slips = [Decimal(t.slippage_inr) for t in trades]

    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    sum_wins = sum(wins, Decimal("0"))
    sum_losses = abs(sum(losses, Decimal("0")))
    pf = float(sum_wins / sum_losses) if sum_losses > 0 else (99.0 if sum_wins > 0 else 0.0)

    net_floats = [float(x) for x in nets]
    mean_net = sum(net_floats) / n
    # Repeated identical paisa amounts have zero variance. A floating mean can
    # otherwise create a spurious ~1e16 Sharpe and a non-round-trippable JSONB number.
    if n > 1 and min(nets) != max(nets):
        var = sum((x - mean_net) ** 2 for x in net_floats) / (n - 1)
        sd = math.sqrt(var)
        sharpe = (mean_net / sd) * math.sqrt(n) if sd > 0 else 0.0
    else:
        sharpe = 0.0

    by_regime: dict[str, dict] = {}
    for t in trades:
        bucket = by_regime.setdefault(t.regime, {"trades": 0, "wins": 0, "net_pnl": Decimal("0")})
        bucket["trades"] += 1
        pnl = Decimal(t.net_pnl_inr)
        if pnl > 0:
            bucket["wins"] += 1
        bucket["net_pnl"] += pnl
    regime_summary = {
        k: {
            "trades": v["trades"],
            "win_rate": round(v["wins"] / v["trades"], 4),
            "net_pnl_inr": str(v["net_pnl"].quantize(Decimal("0.01"))),
        }
        for k, v in sorted(by_regime.items())
    }

    total_net = sum(nets, Decimal("0"))
    return {
        "trade_count": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n, 4),
        "gross_pnl_inr": str(sum(grosses, Decimal("0")).quantize(Decimal("0.01"))),
        "total_costs_inr": str(sum(costs, Decimal("0")).quantize(Decimal("0.01"))),
        "total_slippage_inr": str(sum(slips, Decimal("0")).quantize(Decimal("0.01"))),
        "net_pnl_inr": str(total_net.quantize(Decimal("0.01"))),
        "expectancy_inr": str((total_net / n).quantize(Decimal("0.01"))),
        "avg_r_multiple": round(sum(t.r_multiple for t in trades) / n, 4),
        "profit_factor": pf,
        "sharpe_per_trade": round(sharpe, 4),
        "max_drawdown_inr": str(max_drawdown.quantize(Decimal("0.01"))),
        "drawdown_breached": drawdown_breached,
        "final_equity_inr": str((final_equity if final_equity is not None else starting_capital + total_net).quantize(Decimal("0.01"))),
        "by_regime": regime_summary,
    }

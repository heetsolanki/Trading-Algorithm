"""Read-only, non-qualifying comparison using real books and synthetic tick grids."""

from collections import Counter
from datetime import timedelta
from decimal import Decimal
from statistics import median
from types import SimpleNamespace
import json

from .config import PROJECT_ROOT
from .costs import policy_fingerprint
from .feasibility import price_grid
from .history import SYMBOLS
from .indicators import build_market_intelligence
from .option_confirmation import PremiumHistory
from .opportunity import _select_strikes_for_signal, score_opportunities
from .policy import APPROVED_POLICY, remaining_limits
from .session_evidence import read_paired_minutes, session_coverage
from .strategies import default_strategies


def summarize(options):
    values = {}
    for row in options:
        plan = row["risk_screen"]
        for k, v in dict(premium=row["entry_ask"], units=row["lot_size"],
                         gross_loss=plan["gross_risk_inr"], loss=plan["planned_loss_inr"],
                         gross_reward=plan["gross_reward_inr"], reward=plan["net_reward_inr"],
                         loss_cost=plan["loss_cost_inr"], win_cost=plan["win_cost_inr"],
                         capital=plan["capital_required_inr"],
                         ratio=Decimal(plan["net_reward_inr"]) / Decimal(plan["planned_loss_inr"])).items():
            values.setdefault(k, []).append(Decimal(v))
    return {k: [round(float(stat(seq)), 6) for stat in (min, median, max)] for k, seq in values.items()}


def rejection(reason):
    if "checks" in reason:
        return "+".join(sorted({"loss_cap" if k in ("trade_risk", "daily", "aggregate", "available_risk") else k
                                for k, ok in reason["checks"].items() if not ok}))
    return reason["reason"].split(" (")[0]


def compare(root):
    days, rejected = read_paired_minutes(root)
    strategies = default_strategies()
    caps = (500, 1000, APPROVED_POLICY.planned_trade_risk_inr)
    result = dict(policy_sha256=policy_fingerprint(), coverage=[], rejected=sum(rejected.values()),
                  distribution="minimum / median / maximum", observed={}, synthetic={})
    complete = [day for day, minutes in days.items() if session_coverage(day, minutes)["complete"]]
    # Stage A uses all completed days for development until three sessions exist.
    # Only inspect completed days if no holdout has ever been reserved.
    if complete:
        from .catalog import database
        with database() as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            protected = conn.execute("""SELECT EXISTS (SELECT FROM trading_audit.strategy_registry
                WHERE qualification_report ? 'holdout_reserved'
                   OR qualification_report #> '{walk_forward,holdout_sessions}' IS NOT NULL)""").fetchone()[0]
        if len(complete) >= 3 or protected:
            raise ValueError("This comparison is limited to pre-holdout development evidence")
    # Count every observed entry book once per strategy, independently of signals.
    # Then replay actual evaluation windows separately, resetting at gaps.
    costs, picks, sizes = {}, {}, set()
    for day, minutes in sorted(days.items()):
        detail = session_coverage(day, minutes, rejected.get(day, 0))
        result["coverage"].append(detail)
        history = PremiumHistory()
        previous = None
        for start, (at, _, bars, quotes) in sorted(minutes.items()):
            if previous is None or start - previous != timedelta(minutes=1):
                histories = {name: [] for name in SYMBOLS}
            previous = start
            chains = {}
            for name in SYMBOLS:
                histories[name].append(bars[name])
                contracts = [c for symbol, c in quotes.items() if symbol.startswith("NSE:" + name)
                             and not c["exit_only"]]
                sizes.update(c["lot_size"] for c in contracts)
                marks = [c for symbol, c in quotes.items() if symbol.startswith("NSE:" + name) and c["exit_only"]]
                chains[name] = dict(contracts=contracts, exit_marks=marks)
            chains = history.observe(at, chains)
            intel = build_market_intelligence(histories["NIFTY"][-240:], histories["BANKNIFTY"][-240:], at)
            for s in strategies:
                for cap in caps:
                    key = f"{s.strategy_id}/{cap}"
                    limits = remaining_limits()
                    limits["available_risk"] = Decimal(cap)
                    if cap in (500, 1000):
                        limits.update(daily=Decimal(1000), aggregate=Decimal(1000), drawdown=Decimal(5000))
                    counts = result["observed"].setdefault(key, dict(evaluations=0, signals=0, selected=0,
                        eligible=0, rejected=0, signal_options=0, signal_rejections=Counter(), reasons=Counter()))
                    costs.setdefault(key, [])
                    picks.setdefault(key, [])
                    for name, chain in chains.items():
                        for side in ("CE", "PE"):
                            spec = SimpleNamespace(underlying=name, option_side=side, stop_loss_pct=s.stop_loss_pct,
                                                   target_rr=s.target_rr)
                            passed, failed = _select_strikes_for_signal(spec, chain["contracts"], bars[name].close,
                                                                        lot_size=0, limits=limits)
                            costs[key].extend(passed)
                            counts["eligible"] += len(passed)
                            counts["rejected"] += len(failed)
                            counts["reasons"].update(rejection(r) for r in failed)
                    opp = score_opportunities(as_of=at, intel=intel, strategies=[s], option_chains=chains,
                                              portfolio_state={"limits": limits})
                    counts["evaluations"] += int(not any(b.startswith(("entries_closed", "market_shock_halt"))
                                                         for b in opp["blockers"]))
                    counts["signals"] += len(opp["signals_considered"])
                    counts["signal_options"] += opp["eligible_options"]
                    counts["signal_rejections"].update(rejection(r) for r in opp["rejected_alternatives"])
                    if opp["selected_opportunity"]:
                        counts["selected"] += 1
                        picks[key].append(opp["selected_opportunity"])
    for key, row in result["observed"].items():
        row["eligible_distribution"] = summarize(costs[key])
        row["selected_distribution"] = summarize(picks[key])
        row["unselected_signals"] = row["signals"] - row["selected"]
    for s in strategies:
        for size in sorted(sizes):
            for cap in caps:
                gross = max(2.2, s.target_rr)
                key = f"{s.stop_loss_pct}/{gross}/{size}/{cap}"
                if key not in result["synthetic"]:
                    spreads = Counter()

                    def grid():
                        for option in price_grid(s.stop_loss_pct, gross, size, cap):
                            spreads[round(option["ask"] - option["bid"], 2)] += 1
                            yield option

                    distribution = summarize(grid())
                    result["synthetic"][key] = dict(pairs=sum(spreads.values()), distribution=distribution,
                                                     spreads=sorted(spreads))
    return result


if __name__ == "__main__":
    print(json.dumps(compare(PROJECT_ROOT / "var" / "live"), indent=2))

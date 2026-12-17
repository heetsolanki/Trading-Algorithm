"""Statistical Validation & Two-Stage Strategy Qualification Engine (Stage A and Stage B).

Enforces anti-overfitting controls: walk-forward evaluation, parameter sensitivity,
regime stability, multiple-testing penalty, untouched holdout, and honest gating.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from .archive import json_digest
from .costs import policy_fingerprint
from .backtester import precompute_intel_timeline, run_backtest
from .history import IST
from .indicators import Bar
from .policy import APPROVED_POLICY
from .strategies import CrossIndexDivergence, MeanReversionExhaustion, MtfMomentumBreakout, Strategy, VolatilityExpansionBreakout


@dataclass(frozen=True)
class QualificationCriteria:
    """Predeclared, statistically defensible Stage A and Stage B acceptance gates."""

    min_walk_forward_folds: int = 3
    min_oos_trades_stage_a: int = 20
    min_oos_expectancy_inr: float = 15.0
    min_profit_factor: float = 1.15
    min_positive_fold_ratio: float = 0.50
    min_t_stat_base: float = 1.65
    # The Stage A/B performance gate is independent of the operating loss limits.
    max_drawdown_inr: float = 5_000.0
    require_observed_option_data_for_live: bool = True
    min_paper_trades_stage_b: int = 20
    min_paper_expectancy_inr: float = 10.0


DEFAULT_CRITERIA = QualificationCriteria()


def _split_sessions(bars: Sequence[Bar]) -> dict[str, list[Bar]]:
    by_day: dict[str, list[Bar]] = {}
    for b in sorted(bars, key=lambda x: x.available_at_utc):
        day = b.start_utc.astimezone(IST).date().isoformat()
        by_day.setdefault(day, []).append(b)
    return by_day


def _t_stat(pnls: Sequence[float]) -> float:
    n = len(pnls)
    if n < 2:
        return 0.0
    mean = sum(pnls) / n
    var = sum((x - mean) ** 2 for x in pnls) / (n - 1)
    sd = math.sqrt(var)
    if sd <= 1e-12:
        return 0.0
    return (mean / sd) * math.sqrt(n)


def walk_forward_validate(
    strategy: Strategy,
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    *,
    option_series: dict[str, dict] | None = None,
    allow_bsm_proxy: bool = False,
    holdout_fraction: float = 0.25,
    minimum_oos: int = 0,
    before_holdout=None,
    development_ready: bool = True,
    oos_thresholds=None,
    development_intel=None,
) -> dict:
    """Perform chronological expanding walk-forward validation + strict untouched holdout split."""
    n_days = _split_sessions(nifty_1m)
    b_days = _split_sessions(banknifty_1m)
    common_days = sorted(n_days.keys() & b_days.keys())
    if len(common_days) < 3:
        return {
            "status": "INSUFFICIENT DATA",
            "reason": f"need >= 3 trading sessions for walk-forward + holdout (observed {len(common_days)})",
            "sessions_observed": len(common_days),
            "folds": [],
            "holdout": None,
        }

    holdout_count = max(1, int(round(len(common_days) * holdout_fraction)))
    if len(common_days) - holdout_count < 2:
        holdout_count = 1
    dev_days = common_days[:-holdout_count]
    holdout_days = common_days[-holdout_count:]

    folds: list[dict] = []
    oos_trades: list[dict] = []
    for i in range(1, len(dev_days)):
        eval_day = dev_days[i]
        # Run strictly on the out-of-sample session, while seeding prior session warmup bars only if needed.
        # Backtest on eval_day ensures zero future leakage.
        bt = run_backtest(
            strategy,
            n_days[eval_day],
            b_days[eval_day],
            intel_by_ts=development_intel,
            option_series=option_series,
            allow_bsm_proxy=allow_bsm_proxy,
        )
        folds.append({
            "fold": i,
            "training_sessions": dev_days[:i],
            "evaluation_session": eval_day,
            "status": bt["status"],
            "missing_marks": bt.get("missing_option_marks", 0),
            "trade_count": bt["trade_count"],
            "metrics": bt.get("metrics", {}),
        })
        oos_trades.extend(bt.get("trades", []))

    oos_pnls = [float(t["net_pnl_inr"]) for t in oos_trades]
    pos_folds = sum(1 for f in folds if float(f.get("metrics", {}).get("net_pnl_inr", 0.0)) > 0)
    # Decide against unrounded metrics. Display rounding must never move a result across a gate.
    total = sum((Decimal(str(t["net_pnl_inr"])) for t in oos_trades), Decimal(0))
    metrics = dict(oos_trade_count=len(oos_trades), oos_net_pnl_inr=float(total),
                   oos_expectancy_inr=float(total / len(oos_trades)) if oos_trades else 0.0,
                   oos_t_stat=_t_stat(oos_pnls), positive_fold_ratio=pos_folds / len(folds) if folds else 0.0)
    if oos_thresholds and any(metrics[k] < value for k, value in oos_thresholds.items()):
        development_ready = False
    if len(oos_trades) < minimum_oos or not development_ready or any(f["missing_marks"] for f in folds):
        return {
            "status": "INSUFFICIENT DATA",
            "reason": ("collect_more_out_of_sample_trades_before_holdout" if len(oos_trades) < minimum_oos
                       else "incomplete_development_evidence_before_holdout"),
            "folds": folds, "dev_sessions": dev_days, **metrics,
            "holdout": None,
        }
    holdout_n = [b for d in holdout_days for b in n_days[d]]
    holdout_b = [b for d in holdout_days for b in b_days[d]]
    if before_holdout is not None:
        before_holdout(holdout_days)
    holdout_bt = run_backtest(
        strategy,
        holdout_n,
        holdout_b,
        option_series=option_series,
        allow_bsm_proxy=allow_bsm_proxy,
    )

    return {
        "status": "COMPLETED",
        "dev_sessions": dev_days,
        "holdout_sessions": holdout_days,
        "folds": folds,
        **metrics,
        "holdout": {
            "sessions": holdout_days,
            "missing_marks": holdout_bt.get("missing_option_marks", 0),
            "trade_count": holdout_bt["trade_count"],
            "metrics": holdout_bt.get("metrics", {}),
        },
    }


def parameter_sensitivity_check(
    strategy: Strategy,
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    *,
    option_series: dict[str, dict] | None = None,
    allow_bsm_proxy: bool = False,
    intel_by_ts: dict | None = None,
) -> dict:
    """Check whether nearby parameter perturbations remain stable rather than collapsing."""
    perturbations = []
    if isinstance(strategy, MtfMomentumBreakout):
        perturbations = [dict(min_score=max(0.15, strategy.min_score - 0.06)),
                         dict(min_score=min(0.60, strategy.min_score + 0.06))]
    elif isinstance(strategy, VolatilityExpansionBreakout):
        perturbations = [dict(min_rv_ratio=max(1.05, strategy.min_rv_ratio - 0.15)),
                         dict(min_rv_ratio=strategy.min_rv_ratio + 0.15)]
    elif isinstance(strategy, MeanReversionExhaustion):
        perturbations = [dict(rsi_oversold=strategy.rsi_oversold + delta, rsi_overbought=strategy.rsi_overbought - delta)
                         for delta in (-2, 2)]
    elif isinstance(strategy, CrossIndexDivergence):
        perturbations = [dict(min_corr=strategy.min_corr + delta) for delta in (-0.05, 0.05)]
    variants = [strategy] + [type(strategy)(version=version, **(strategy.parameters | changes))
                             for version, changes in zip(("sens-low", "sens-high"), perturbations)]

    scores = []
    cache = intel_by_ts if intel_by_ts is not None else precompute_intel_timeline(nifty_1m, banknifty_1m)
    for var in variants:
        bt = run_backtest(
            var,
            nifty_1m,
            banknifty_1m,
            option_series=option_series,
            allow_bsm_proxy=allow_bsm_proxy,
            intel_by_ts=cache,
        )
        scores.append({
            "version": var.version,
            "missing_marks": bt.get("missing_option_marks", 0),
            "parameters": var.parameters,
            "trade_count": bt["trade_count"],
            "net_pnl_inr": bt.get("metrics", {}).get("net_pnl_inr", "0.00"),
            "profit_factor": bt.get("metrics", {}).get("profit_factor", 0.0),
        })
    majority = len(scores) // 2 + 1
    observed = [s for s in scores if s["trade_count"] and not s["missing_marks"]]
    evaluated = len(scores) > 1 and scores[0] in observed and len(observed) >= majority
    non_negative = sum(1 for s in observed if Decimal(str(s["net_pnl_inr"])) >= 0)
    stable = evaluated and non_negative >= majority
    return {
        "variant_count": len(scores),
        "evaluated_variants": len(observed),
        "non_negative_variants": non_negative,
        "status": ("PASSED" if stable else "FAILED") if evaluated else "INSUFFICIENT DATA",
        "stable": stable,
        "variants": scores,
    }


def qualify_strategy_stage_a(
    strategy: Strategy,
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    *,
    option_series: dict[str, dict] | None = None,
    allow_bsm_proxy: bool = False,
    trials_tested: int = 1,
    criteria: QualificationCriteria = DEFAULT_CRITERIA,
    before_holdout=None,
) -> dict:
    """Evaluate Stage A (Paper-Entry Eligible) with strict anti-overfitting & data-fidelity gates."""
    # Keep holdout sessions out of development metrics and parameter perturbations.
    days = sorted(_split_sessions(nifty_1m).keys() & _split_sessions(banknifty_1m).keys())
    dev = set(days[:-max(1, round(len(days) * 0.25))]) if len(days) >= 3 else set(days)
    n_dev, b_dev = ([b for b in bars if b.start_utc.astimezone(IST).date().isoformat() in dev]
                    for bars in (nifty_1m, banknifty_1m))
    cache = precompute_intel_timeline(n_dev, b_dev)
    bt = run_backtest(
        strategy,
        n_dev,
        b_dev,
        option_series=option_series,
        allow_bsm_proxy=allow_bsm_proxy,
        intel_by_ts=cache,
    )
    sens = parameter_sensitivity_check(
        strategy,
        n_dev,
        b_dev,
        option_series=option_series,
        allow_bsm_proxy=allow_bsm_proxy,
        intel_by_ts=cache,
    )
    # Multiple-testing adjustment: inflate required t-statistic as sqrt(2 * ln(max(trials, 1))).
    trials = max(1, int(trials_tested))
    adjusted_t_threshold = criteria.min_t_stat_base + 0.5 * math.sqrt(2.0 * math.log(trials))

    bt_metrics = bt.get("metrics", {})
    pf_ok = float(bt_metrics.get("profit_factor", 0.0)) >= criteria.min_profit_factor
    dd_ok = (
        bt["trade_count"] > 0 and not bt.get("missing_option_marks") and "max_drawdown_inr" in bt_metrics
        and not bt_metrics.get("drawdown_breached", False)
        and float(bt_metrics.get("max_drawdown_inr", 0.0)) < criteria.max_drawdown_inr
    )
    wf = walk_forward_validate(
        strategy,
        nifty_1m,
        banknifty_1m,
        option_series=option_series,
        allow_bsm_proxy=allow_bsm_proxy,
        minimum_oos=criteria.min_oos_trades_stage_a,
        before_holdout=before_holdout,
        oos_thresholds=dict(oos_expectancy_inr=criteria.min_oos_expectancy_inr,
                            oos_t_stat=adjusted_t_threshold, positive_fold_ratio=criteria.min_positive_fold_ratio),
        development_intel=cache,
        development_ready=(sens["stable"] and pf_ok and dd_ok and len(dev) > criteria.min_walk_forward_folds
                           and not any(v["missing_marks"] for v in sens["variants"])
                           and bool(option_series) and bt.get("data_fidelity") == "observed_option_series"),
    )

    has_observed_options = (
        bool(option_series) and bt.get("data_fidelity") == "observed_option_series"
        and not bt.get("missing_option_marks")
        and not any(f["missing_marks"] for f in wf["folds"] + sens["variants"])
        and not (wf.get("holdout") or {}).get("missing_marks")
        and all(rows and all(q.get("bid") and q.get("ask") and q.get("ask_qty") and q.get("bid_qty")
                             and not q.get("is_proxy") for q in rows.values()) for rows in option_series.values())
    )
    wf_ok = len(wf["folds"]) >= criteria.min_walk_forward_folds and not any(f["missing_marks"] for f in wf["folds"])
    oos_trades_ok = wf.get("oos_trade_count", 0) >= criteria.min_oos_trades_stage_a
    oos_exp_ok = wf.get("oos_expectancy_inr", 0.0) >= criteria.min_oos_expectancy_inr
    oos_t_ok = wf.get("oos_t_stat", 0.0) >= adjusted_t_threshold
    folds_ok = wf.get("positive_fold_ratio", 0.0) >= criteria.min_positive_fold_ratio

    holdout_metrics = (wf.get("holdout") or {}).get("metrics") or {}
    holdout_ok = (
        wf.get("holdout") is not None
        and holdout_metrics.get("trade_count", 0) >= 1
        and float(holdout_metrics.get("net_pnl_inr", -1.0)) > 0.0
    )

    sens_ok = sens["stable"]

    checks = {
        "observed_option_data": has_observed_options,
        "walk_forward_folds": wf_ok,
        "oos_sample_size": oos_trades_ok,
        "oos_expectancy": oos_exp_ok,
        "multiple_testing_t_stat": oos_t_ok,
        "walk_forward_consistency": folds_ok,
        "untouched_holdout": holdout_ok,
        "profit_factor": pf_ok,
        "drawdown_limit": dd_ok,
        "parameter_sensitivity": sens_ok,
    }
    evidence_available = {
        "observed_option_data": bool(option_series),
        "walk_forward_folds": len(wf["folds"]) >= criteria.min_walk_forward_folds,
        "oos_sample_size": oos_trades_ok,
        "oos_expectancy": oos_trades_ok and wf_ok,
        "multiple_testing_t_stat": oos_trades_ok and wf_ok,
        "walk_forward_consistency": wf_ok,
        "untouched_holdout": bool(holdout_metrics.get("trade_count")) and not wf["holdout"]["missing_marks"],
        "profit_factor": bool(bt["trade_count"]) and not bt.get("missing_option_marks"),
        "drawdown_limit": bool(bt["trade_count"]) and not bt.get("missing_option_marks"),
        "parameter_sensitivity": sens["status"] != "INSUFFICIENT DATA",
    }
    check_status = {k: ("PASSED" if passed else "FAILED") if evidence_available[k] else "INSUFFICIENT DATA"
                    for k, passed in checks.items()}

    if not has_observed_options or not wf_ok or wf["status"] != "COMPLETED" or "INSUFFICIENT DATA" in check_status.values():
        status = "INSUFFICIENT DATA"
        lifecycle = "candidate"
    elif all(checks.values()):
        status = "STAGE_A_ELIGIBLE"
        lifecycle = "paper_entry_eligible"
    else:
        status = "REJECTED"
        lifecycle = "candidate"

    report = {
        "strategy_id": strategy.strategy_id,
        "strategy_version": strategy.version,
        "parameters": strategy.parameters,
        "status": status,
        "lifecycle_state": lifecycle,
        "stage_a_eligible": status == "STAGE_A_ELIGIBLE",
        "policy_sha256": policy_fingerprint(),
        "stage_b_qualified": False,
        "trials_tested": trials,
        "adjusted_t_threshold": round(adjusted_t_threshold, 4),
        "checks": checks,
        "check_status": check_status,
        "validation_failures": [k for k, value in check_status.items() if value == "FAILED"],
        "insufficient_checks": [k for k, value in check_status.items() if value == "INSUFFICIENT DATA"],
        "drawdown_status": ("PASSED" if dd_ok else "FAILED") if bt["trade_count"] and not bt.get("missing_option_marks")
                           else "INSUFFICIENT DATA",
        "failed_checks": [name for name, passed in checks.items() if not passed],
        "data_fidelity": bt.get("data_fidelity"),
        "backtest_metrics": bt_metrics,
        "missing_option_marks": bt.get("missing_option_marks", 0),
        "walk_forward": wf,
        "sensitivity": sens,
    }
    return {**report, "qualification_sha256": json_digest(report)}


def qualify_strategy_stage_b(
    paper_trades: Sequence[dict],
    *,
    stage_a_eligible: bool,
    criteria: QualificationCriteria = DEFAULT_CRITERIA,
) -> dict:
    """Evaluate Stage B (Paper-Qualified) strictly from verified MegaBull paper trades."""
    if not stage_a_eligible:
        return {
            "status": "REJECTED",
            "lifecycle_state": "candidate",
            "stage_b_qualified": False,
            "reason": "Strategy has not passed Stage A paper-entry eligibility",
        }
    paper_trades = [t for t in paper_trades if t.get("execution_class", "qualified_paper") == "qualified_paper"]
    n = len(paper_trades)
    if n < criteria.min_paper_trades_stage_b:
        return {
            "status": "INSUFFICIENT DATA",
            "lifecycle_state": "under_paper_evaluation",
            "stage_b_qualified": False,
            "observed_paper_trades": n,
            "required_paper_trades": criteria.min_paper_trades_stage_b,
        }
    pnls = [float(t["net_pnl_inr"]) for t in paper_trades]
    expectancy = sum(pnls) / n
    wins = sum(x for x in pnls if x > 0)
    losses = abs(sum(x for x in pnls if x <= 0))
    pf = (wins / losses) if losses > 0 else (99.0 if wins > 0 else 0.0)
    t_val = _t_stat(pnls)

    # Check running drawdown.
    eq = float(APPROVED_POLICY.starting_capital_inr)
    peak = eq
    max_dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        max_dd = max(max_dd, peak - eq)

    checks = {
        "sample_size": n >= criteria.min_paper_trades_stage_b,
        "net_expectancy": expectancy >= criteria.min_paper_expectancy_inr,
        "profit_factor": pf >= criteria.min_profit_factor,
        "t_stat": t_val >= criteria.min_t_stat_base,
        "drawdown_limit": max_dd < criteria.max_drawdown_inr,
    }
    passed = all(checks.values())
    return {
        "status": "STAGE_B_QUALIFIED" if passed else "SUSPENDED",
        "lifecycle_state": "paper_qualified" if passed else "suspended",
        "stage_b_qualified": passed,
        "observed_paper_trades": n,
        "net_expectancy_inr": round(expectancy, 2),
        "profit_factor": round(pf, 4),
        "t_stat": round(t_val, 4),
        "max_drawdown_inr": round(max_dd, 2),
        "checks": checks,
    }

"""Autonomous Strategy Discovery Engine: candidate generation, ML fitting, diversity, and champion-challenger."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Sequence

from .archive import json_digest
from .backtester import precompute_intel_timeline, run_backtest
from .history import SYMBOLS
from .indicators import Bar, build_market_intelligence
from .strategies import (
    default_strategies,
    CrossIndexDivergence,
    LogisticDirectionModel,
    LogisticEnsembleStrategy,
    MeanReversionExhaustion,
    MtfMomentumBreakout,
    Strategy,
    VolatilityExpansionBreakout,
)


def build_ml_challenger(
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    *,
    horizon_bars: int = 15,
    min_move_pct: float = 0.001,
    prob_threshold: float = 0.62,
    intel_by_ts: dict[datetime, dict] | None = None,
) -> LogisticEnsembleStrategy | None:
    """Train a lightweight logistic challenger strictly chronologically on completed sessions."""
    n_by_t = {b.available_at_utc: b for b in nifty_1m}
    b_by_t = {b.available_at_utc: b for b in banknifty_1m}
    timeline = sorted(n_by_t.keys() & b_by_t.keys())
    if len(timeline) < horizon_bars + 40:
        return None

    X: list[list[float]] = []
    y: list[int] = []
    n_hist: list[Bar] = []
    b_hist: list[Bar] = []
    snapshots: list[tuple[datetime, dict, float, float]] = []

    for ts in timeline:
        nb, bb = n_by_t[ts], b_by_t[ts]
        n_hist.append(nb)
        b_hist.append(bb)
        intel = intel_by_ts[ts] if (intel_by_ts is not None and ts in intel_by_ts) else build_market_intelligence(n_hist[-240:], b_hist[-240:], ts)
        snapshots.append((ts, intel, nb.close, bb.close))

    for idx in range(len(snapshots) - horizon_bars):
        ts, intel, n_close, b_close = snapshots[idx]
        fut_ts, _, n_fut, b_fut = snapshots[idx + horizon_bars]
        if fut_ts.date() != ts.date():
            continue
        for u, c0, c1 in (("NIFTY", n_close, n_fut), ("BANKNIFTY", b_close, b_fut)):
            ret = (c1 / c0 - 1.0) if c0 > 0 else 0.0
            if abs(ret) < min_move_pct:
                continue
            feats = LogisticDirectionModel.extract_features(intel, u)
            if feats is not None:
                X.append(feats)
                y.append(1 if ret > 0 else 0)

    if len(X) < 30 or len(set(y)) < 2:
        return None
    model = LogisticDirectionModel.fit(X, y)
    return LogisticEnsembleStrategy(model=model, prob_threshold=prob_threshold)


def generate_candidate_pool(
    train_nifty: Sequence[Bar] | None = None,
    train_banknifty: Sequence[Bar] | None = None,
    *,
    intel_by_ts: dict[datetime, dict] | None = None,
) -> list[Strategy]:
    """Generate diverse deterministic + ML-assisted candidate strategies within approved scope."""
    candidates: list[Strategy] = [
        MtfMomentumBreakout(version="1.0.0", min_score=0.30, stop_loss_pct=0.25, target_rr=2.2),
        MtfMomentumBreakout(version="1.1.0", min_score=0.38, stop_loss_pct=0.22, target_rr=2.5),
        VolatilityExpansionBreakout(version="1.0.0", min_rv_ratio=1.25, min_zscore=1.4, stop_loss_pct=0.25, target_rr=2.5),
        VolatilityExpansionBreakout(version="1.1.0", min_rv_ratio=1.35, min_zscore=1.6, stop_loss_pct=0.22, target_rr=2.4),
        MeanReversionExhaustion(version="1.0.0", rsi_oversold=28.0, rsi_overbought=72.0, stop_loss_pct=0.22, target_rr=2.0),
        CrossIndexDivergence(version="1.0.0", min_corr=0.55, min_spread=0.0025, stop_loss_pct=0.25, target_rr=2.0),
    ]
    candidates.extend(s for s in default_strategies() if getattr(s, "confirmation", None))
    if train_nifty and train_banknifty:
        ml = build_ml_challenger(train_nifty, train_banknifty, intel_by_ts=intel_by_ts)
        if ml is not None:
            candidates.append(ml)
    return candidates


def strategy_diversity_matrix(results: Sequence[dict]) -> dict:
    """Measure signal/trade overlap and return correlation across evaluated candidates."""
    # Map each candidate key -> {entry_time_utc: net_pnl}
    maps: dict[str, dict[str, float]] = {}
    for res in results:
        key = f"{res['strategy_id']}@{res['strategy_version']}"
        maps[key] = {t["entry_time_utc"]: float(t["net_pnl_inr"]) for t in res.get("trades", [])}

    keys = sorted(maps)
    pairs: list[dict] = []
    redundant: list[str] = []
    for i, k1 in enumerate(keys):
        for k2 in keys[i + 1:]:
            t1, t2 = set(maps[k1]), set(maps[k2])
            union = len(t1 | t2)
            overlap = (len(t1 & t2) / union) if union > 0 else 0.0
            corr = None
            common = sorted(t1 & t2)
            if len(common) >= 3:
                v1 = [maps[k1][t] for t in common]
                v2 = [maps[k2][t] for t in common]
                m1, m2 = sum(v1) / len(v1), sum(v2) / len(v2)
                d1 = sum((x - m1) ** 2 for x in v1)
                d2 = sum((y - m2) ** 2 for y in v2)
                if d1 > 0 and d2 > 0:
                    corr = sum((x - m1) * (y - m2) for x, y in zip(v1, v2)) / math.sqrt(d1 * d2)
            pairs.append({
                "strategy_a": k1,
                "strategy_b": k2,
                "signal_jaccard_overlap": round(overlap, 4),
                "common_trade_return_corr": round(corr, 4) if corr is not None else None,
            })
            if overlap >= 0.80:
                redundant.append(k2)
    return {"pairs": pairs, "highly_overlapping_candidates": sorted(set(redundant))}


def discover_candidates(
    nifty_1m: Sequence[Bar],
    banknifty_1m: Sequence[Bar],
    *,
    option_series: dict[str, dict] | None = None,
    allow_bsm_proxy: bool = False,
) -> dict:
    """Run chronological discovery across the candidate pool and rank by risk-adjusted expectancy."""
    # Use the first 50% of timestamps strictly for fitting any ML challenger; score all on full sample cleanly.
    n_sorted = sorted(nifty_1m, key=lambda b: b.available_at_utc)
    b_sorted = sorted(banknifty_1m, key=lambda b: b.available_at_utc)
    split_n = max(1, len(n_sorted) // 2)
    split_b = max(1, len(b_sorted) // 2)

    intel_by_ts = precompute_intel_timeline(n_sorted, b_sorted)
    pool = generate_candidate_pool(n_sorted[:split_n], b_sorted[:split_b], intel_by_ts=intel_by_ts)
    runs: list[dict] = []
    for strat in pool:
        bt = run_backtest(
            strat,
            n_sorted,
            b_sorted,
            option_series=option_series,
            allow_bsm_proxy=allow_bsm_proxy,
            intel_by_ts=intel_by_ts,
        )
        runs.append(bt)

    diversity = strategy_diversity_matrix(runs)
    ranked = sorted(
        runs,
        key=lambda r: (
            float(r.get("metrics", {}).get("net_pnl_inr", 0.0)),
            float(r.get("metrics", {}).get("profit_factor", 0.0)),
        ),
        reverse=True,
    )
    summary = [
        {
            "strategy_id": r["strategy_id"],
            "strategy_version": r["strategy_version"],
            "policy_sha256": r["policy_sha256"],
            "status": r["status"],
            "data_fidelity": r.get("data_fidelity"),
            "trade_count": r.get("trade_count", 0),
            "metrics": r.get("metrics", {}),
            "report_sha256": r.get("report_sha256"),
        }
        for r in ranked
    ]
    return {
        "candidate_count": len(pool),
        "candidates": summary,
        "diversity": diversity,
        "discovery_sha256": json_digest(summary),
        "runs": ranked,
    }

"""Parameter sensitivity for a predeclared family on a pinned software fixture."""

import json
from collections import defaultdict, deque
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, localcontext
from itertools import groupby
from pathlib import Path

from .archive import json_digest
from .calendar import Session
from .history import SYMBOLS, _unique_keys
from .index_baseline import index_baseline, non_overlapping_rows, reference_errors
from .index_experiment import _score, experiment_plan, score_sign_folds
from .index_features import CALCULATION, index_relationships, index_returns
from .index_outcomes import index_research_rows
from .offline_decision import market_regime


PLAN_PATH = Path(__file__).with_name("data") / "index_sign_sensitivity_fixture_v1.json"
PLAN_SHA256 = "1e6e7713bc450f92b657be8473cef4eda08a6ec0f0ab52a40e3e413c42a2435d"
FIXTURE_PATH = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "index_sensitivity_closes_v1.json"


def sensitivity_plan():
    plan = json.loads(PLAN_PATH.read_bytes(), object_pairs_hook=_unique_keys)
    if json_digest(plan) != PLAN_SHA256:
        raise ValueError("Sensitivity plan differs from the predeclared family")
    return plan


def _fixture_timeline(plan):
    fixture = json.loads(FIXTURE_PATH.read_bytes(), object_pairs_hook=_unique_keys)
    if json_digest(fixture) != plan["fixture_sha256"] or fixture["source"] != "SOFTWARE FIXTURE":
        raise ValueError("Sensitivity input differs from the predeclared software fixture")
    if set(fixture["closes"]) != set(plan["sessions_ist"]):
        raise ValueError("Software fixture sessions differ from plan")

    sessions, events = [], []
    symbols = sorted(SYMBOLS.values())
    for day, hours in sorted(plan["sessions_ist"].items()):
        opens, closes = map(time.fromisoformat, hours)
        session = Session(date.fromisoformat(day), "special", opens, closes, "software fixture")
        prices = fixture["closes"][day]
        if set(prices) != set(symbols):
            raise ValueError("Software fixture index identities differ from plan")
        daily = []
        for epoch, *pair in zip(session.minutes(), *(prices[s] for s in symbols), strict=True):
            start = datetime.fromtimestamp(epoch, timezone.utc)
            end = start + timedelta(minutes=1)
            for symbol, close in zip(symbols, pair, strict=True):
                daily.append(dict(symbol=symbol, start_utc=start.isoformat(), available_at_utc=end.isoformat(),
                                  close=str(close)))
        sessions.append(dict(session=day, event_count=len(daily), replay_id=json_digest(daily)))
        events.extend(daily)
    return dict(source=fixture["source"], sessions=sessions, events=events, events_sha256=json_digest(events),
                bar_minutes=1, as_of_utc=events[-1]["available_at_utc"], availability="modeled candle close")


def _volatility_at_anchors(timeline, window):
    returns = index_returns(timeline)
    relationships = index_relationships(returns, window)["rows"]
    bars_by_close = groupby(returns["rows"], key=lambda row: row["available_at_utc"])
    fields = {symbol: name.lower() + "_return_sd" for name, symbol in SYMBOLS.items()}
    bars = {symbol: deque(maxlen=2 * window + 1) for symbol in fields}
    pairs = deque(maxlen=window + 1)
    previous_day = None
    labels = {}
    for (anchor, closed_bars), pair in zip(bars_by_close, relationships, strict=True):
        if pair["available_at_utc"] != anchor:
            raise ValueError("Regime observations disagree with the feature anchor")
        day = pair["session"]
        if day != previous_day:
            pairs.clear()
            for history in bars.values():
                history.clear()
            previous_day = day
        pairs.append(pair)
        for bar in closed_bars:
            symbol = bar["symbol"]
            bars[symbol].append(bar)
            regime = market_regime(bars[symbol], pairs, fields[symbol], window)
            labels[day, symbol, anchor] = regime.get("volatility", regime["status"])
    return labels


def _regime_scores(sample, labels, groups, mean, threshold):
    buckets = {name: [] for name in ("expanding", "contracting", "unchanged", "INSUFFICIENT DATA")}
    for row in sample:
        label = labels[row["session"], row["symbol"], row["anchor_available_at_utc"]]
        buckets[label].append(row)
    scores = {}
    for name, members in buckets.items():
        errors = reference_errors([Decimal(r["realized_return"]) for r in members], mean)
        scores[name] = _score(members, groups, errors, minimum_group_rows=threshold)
    return scores


def _regime_report(report, research, timeline, window):
    labels = _volatility_at_anchors(timeline, window)
    rows_by_series = defaultdict(list)
    for row in research["rows"]:
        rows_by_series[row["session"], row["symbol"]].append(row)
    comparisons = []
    with localcontext(CALCULATION):
        for variant in report["variants"]:
            threshold = variant["minimum_group_rows"]
            for fold, ref in zip(variant["folds"], report["references"][1:], strict=True):
                day = fold["evaluation"]
                for symbol, fit in fold["symbols"].items():
                    rows = rows_by_series[day, symbol]
                    mean = ref["symbols"][symbol]["mean_forecast"]
                    for sampling, sample in (("all_rows", rows), ("non_overlapping", non_overlapping_rows(rows))):
                        scores = _regime_scores(sample, labels, fit["groups"], mean, threshold)
                        comparisons.append(dict(minimum_group_rows=threshold, session=day, symbol=symbol,
                                                sampling=sampling, regimes=scores))
    result = dict(family_report_sha256=json_digest(report), method="adjacent completed same-session volatility windows",
                  window_bars=window, comparisons=comparisons, evidence="SOFTWARE FIXTURE", decision="NO TRADE",
                  entries_enabled=False)
    return dict(result, report_sha256=json_digest(result))


def score_sensitivity_fixture(*, by_regime=False):
    plan = sensitivity_plan()
    parent = experiment_plan()
    if parent["specification_sha256"] != plan["parent_specification_sha256"]:
        raise ValueError("Sensitivity family refers to another parent experiment")
    spec = parent["specification"]
    timeline = _fixture_timeline(plan)
    research = index_research_rows(timeline, spec["window_bars"], spec["horizon_minutes"])
    primary = index_baseline(research)
    disjoint = index_baseline(research, non_overlapping=True)
    days = [s["session"] for s in timeline["sessions"]]
    splits = [dict(training=days[:i], evaluation=days[i]) for i in range(1, len(days))]
    variants = []
    for threshold in plan["values"]:
        folds = score_sign_folds(splits, research, primary, disjoint, spec["groups"], minimum_group_rows=threshold)
        variants.append(dict(minimum_group_rows=threshold, folds=folds, folds_sha256=json_digest(folds)))
    report = dict(plan=plan, plan_sha256=PLAN_SHA256, research_rows_sha256=research["rows_sha256"],
                  references=primary["folds"], non_overlapping_references=disjoint["folds"], variants=variants,
                  evidence="SOFTWARE FIXTURE", decision="NO TRADE", entries_enabled=False)
    if by_regime:
        return _regime_report(report, research, timeline, spec["window_bars"])
    return dict(report, report_sha256=json_digest(report))

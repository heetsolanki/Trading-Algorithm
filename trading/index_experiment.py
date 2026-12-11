"""Pinned development experiment for the sign of the anchor bar's index return."""

import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext
from pathlib import Path

from .archive import json_digest
from .catalog import fail_experiment_attempt, record_strategy_experiment, replay_catalog_sessions, start_experiment_attempt
from .history import SYMBOLS
from .index_baseline import index_baseline, non_overlapping_rows
from .index_features import CALCULATION, fraction_text
from .index_outcomes import index_research_rows


SPEC_PATH = Path(__file__).with_name("data") / "index_return_sign_v1.json"
SPEC_SHA256 = "f9c7e4b22ffbd8766eb9d06154f69fe881847b9f6e6d27b4fe7fbe3083ad598f"


def experiment_plan():
    specification = json.loads(SPEC_PATH.read_bytes())
    if json_digest(specification) != SPEC_SHA256:
        raise ValueError("Index experiment specification differs from its registered digest")
    days = sorted(specification["sessions"])
    folds = [dict(training=days[:i], evaluation=days[i]) for i in range(1, len(days))]
    return dict(specification=specification, specification_sha256=SPEC_SHA256, folds=folds,
                evidence="DEVELOPMENT ONLY", decision="NO TRADE", entries_enabled=False)


def _development_rows(root, spec):
    pins = spec["sessions"]
    timeline = replay_catalog_sessions(root, list(pins.values()), datetime.fromisoformat(spec["as_of"]),
                                       inventory_sha256=spec["archive_inventory_sha256"])
    sessions = [(s["session"], s["replay_id"]) for s in timeline["sessions"]]
    if (sessions != sorted(pins.items()) or timeline["bar_minutes"] != spec["bar_minutes"]
            or timeline["source"] != spec["source"]):
        raise ValueError("Index replay does not match the registered development sessions")
    research = index_research_rows(timeline, spec["window_bars"], spec["horizon_minutes"])
    if research["rows_sha256"] != spec["research_rows_sha256"]:
        raise ValueError("Research rows differ from the registered development data")
    return research


def _sign(row):
    value = Decimal(row["features"]["simple_return"])
    if value == 0:
        return "zero"
    return "negative" if value < 0 else "positive"


def _fit(training, groups, prior_mean, *, minimum_group_rows=1):
    outcomes = defaultdict(list)
    for row in training:
        outcomes[_sign(row)].append(Decimal(row["realized_return"]))
    forecasts = {}
    for group in groups:
        values = outcomes[group]
        mean = fraction_text(sum(values) / len(values)) if len(values) >= minimum_group_rows else prior_mean
        forecasts[group] = dict(training_rows=len(values), forecast=mean)
    return forecasts


def _score(rows, forecasts, reference, *, minimum_group_rows=1):
    total_error = Decimal(0)
    predictions = []
    fallback_rows = 0
    for row in rows:
        group = forecasts[_sign(row)]
        prediction = group["forecast"]
        total_error += abs(Decimal(prediction) - Decimal(row["realized_return"]))
        predictions.append((row["anchor_available_at_utc"], row["outcome_available_at_utc"], prediction))
        fallback_rows += int(group["training_rows"] < minimum_group_rows)
    return dict(scored_rows=len(rows), fallback_rows=fallback_rows, predictions_sha256=json_digest(predictions),
                feature_mae=fraction_text(total_error / len(rows)) if rows else None,
                prior_mean_mae=reference["mean_forecast_mae"], zero_mae=reference["zero_forecast_mae"])


def score_sign_folds(splits, research, primary, sensitivity, groups, *, minimum_group_rows=1):
    if type(minimum_group_rows) is not int or minimum_group_rows < 1:
        raise ValueError("Minimum sign-group training size must be a positive integer")
    by_day_symbol = defaultdict(list)
    for row in research["rows"]:
        by_day_symbol[row["session"], row["symbol"]].append(row)
    folds = []
    days = [s["session"] for s in research["sessions"]]
    if days != sorted(set(days)):
        raise ValueError("Expected unique chronological research sessions")
    with localcontext(CALCULATION):
        inputs = zip(splits, primary["folds"][1:], sensitivity["folds"][1:], research["sessions"][1:], strict=True)
        for i, (split, full, sampled, session) in enumerate(inputs, 1):
            day = split["evaluation"]
            if (split["training"] != days[:i] or day != session["session"] or full["session"] != day
                    or sampled["session"] != day or full["replay_id"] != session["replay_id"]
                    or sampled["replay_id"] != session["replay_id"]):
                raise ValueError("Reference folds disagree with the registered evaluation dates")
            symbols = {}
            for symbol in SYMBOLS.values():
                train = [r for earlier in split["training"] for r in by_day_symbol[earlier, symbol]]
                evaluation = by_day_symbol[day, symbol]
                reference = full["symbols"][symbol]
                forecasts = _fit(train, groups, reference["mean_forecast"], minimum_group_rows=minimum_group_rows)
                symbols[symbol] = dict(training_rows=len(train), training_through_utc=reference["training_through_utc"],
                                       groups=forecasts, all_rows=_score(evaluation, forecasts, reference,
                                                                        minimum_group_rows=minimum_group_rows),
                                       non_overlapping=_score(list(non_overlapping_rows(evaluation)), forecasts,
                                                              sampled["symbols"][symbol], minimum_group_rows=minimum_group_rows))
            folds.append(dict(**split, replay_id=full["replay_id"], symbols=symbols))
    return folds


def run_experiment(root):
    plan = experiment_plan()
    spec = plan["specification"]
    research = _development_rows(root, spec)
    primary = index_baseline(research)
    sensitivity = index_baseline(research, non_overlapping=True)
    folds = score_sign_folds(plan["folds"], research, primary, sensitivity, spec["groups"])
    return dict(
        experiment=spec["experiment"],
        specification=spec,
        specification_sha256=plan["specification_sha256"],
        research_rows_sha256=research["rows_sha256"],
        reference_folds=primary["folds"],
        reference_folds_sha256=primary["folds_sha256"],
        non_overlapping_reference_folds=sensitivity["folds"],
        non_overlapping_reference_folds_sha256=sensitivity["folds_sha256"],
        folds=folds,
        folds_sha256=json_digest(folds),
        evidence="DEVELOPMENT ONLY",
        decision="NO TRADE",
        entries_enabled=False,
    )


def run_recorded_experiment(root):
    attempt = start_experiment_attempt(experiment_plan()["specification"])
    phase = "evaluation"
    try:
        result = run_experiment(root)
        phase = "recording"
        receipt = record_strategy_experiment(result, attempt_id=attempt)
    except Exception:
        fail_experiment_attempt(attempt, phase)
        raise
    return dict(result, persistence=dict(receipt, attempt_id=attempt))

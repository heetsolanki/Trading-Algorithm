"""Chronological holdout scoring for sealed software fixtures of the registered index rule."""

import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext

from .archive import digest, json_digest
from .catalog import read_strategy_experiment
from .history import SYMBOLS, _price, _unique_keys
from .index_baseline import non_overlapping_rows, reference_errors
from .index_experiment import _score, experiment_plan
from .index_features import CALCULATION, fraction_text
from .index_outcomes import index_research_rows
from .qualification import _walk_forward


FIXTURE_PROTOCOL = dict(metric="Per-index and per-session MAE on all and non-overlapping matured rows",
                        reference="Frozen last development fold prior mean and zero return",
                        acceptance_rule="Software fixture comparison only")


def _fixture_timeline(sealed, first, last, calendar):
    payload = json.loads(sealed, object_pairs_hook=_unique_keys)
    if (not isinstance(payload, dict) or payload.get("source") != "SOFTWARE FIXTURE"
            or set(payload) != {"source", "bar_minutes", "as_of_utc", "events"}
            or type(payload["bar_minutes"]) is not int or payload["bar_minutes"] != 1
            or not isinstance(payload["events"], list)):
        raise ValueError("Expected a one-minute index software fixture")
    cutoff = datetime.fromisoformat(payload["as_of_utc"])
    if cutoff.utcoffset() != timedelta(0):
        raise ValueError("Fixture maturity cutoff must be in UTC")
    events = payload["events"]
    sessions = []
    offset = 0
    symbols = sorted(SYMBOLS.values())
    for days_after_start in range((last - first).days + 1):
        day = first + timedelta(days=days_after_start)
        session = calendar.get(day)
        if session is None or session.day != day:
            raise ValueError("Calendar coverage missing for declared holdout dates")
        if session.kind == "holiday":
            continue
        minutes = session.minutes()
        if not minutes or minutes[-1] + 60 > cutoff.timestamp():
            raise ValueError("Session close exceeds fixture maturity cutoff or session is empty")
        start_offset = offset
        for start in minutes:
            opened = datetime.fromtimestamp(start, timezone.utc)
            closed = opened + timedelta(minutes=1)
            for symbol in symbols:
                if offset >= len(events):
                    raise ValueError("Missing bars in fixture session")
                event = events[offset]
                if (not isinstance(event, dict) or set(event) != {"start_utc", "available_at_utc", "symbol", "close"}
                        or (event["start_utc"], event["available_at_utc"], event["symbol"])
                        != (opened.isoformat(), closed.isoformat(), symbol)):
                    raise ValueError("Fixture instrument, minute order or availability differs from schedule")
                if not isinstance(event["close"], str):
                    raise ValueError("Expected a decimal close string")
                _price(Decimal(event["close"]))
                offset += 1
        sessions.append(dict(session=day.isoformat(), event_count=offset - start_offset))
    if offset != len(events) or not sessions:
        raise ValueError("Extra bars or no trading sessions in the declared holdout")
    return dict(payload, sessions=sessions, events_sha256=json_digest(events), availability="modeled candle close")


def _frozen_fit(report, first_open):
    if _walk_forward(report)["status"] != "DEVELOPMENT ONLY":
        raise ValueError("Unsupported candidate chronology")
    fold = report["folds"][-1]
    reference = report["reference_folds"][-1]
    fits = {}
    for symbol, fitted in fold["symbols"].items():
        if datetime.fromisoformat(fitted["training_through_utc"]) >= first_open:
            raise ValueError("Training cutoff overlaps holdout")
        groups = fitted["groups"]
        prior = reference["symbols"][symbol]["mean_forecast"]
        if set(groups) != set(report["specification"]["groups"]):
            raise ValueError("Incomplete frozen sign groups")
        for group in groups.values():
            count = group["training_rows"]
            if type(count) is not int or count < 0 or (count == 0 and group["forecast"] != prior):
                raise ValueError("Invalid frozen group count or fallback")
        for value in [prior, *(group["forecast"] for group in groups.values())]:
            number = Decimal(value)
            if not number.is_finite() or fraction_text(number) != value:
                raise ValueError("Invalid frozen forecast")
        if sum(g["training_rows"] for g in groups.values()) != fitted["training_rows"]:
            raise ValueError("Frozen sign groups disagree with training size")
        fits[symbol] = dict(groups=groups, prior_mean=prior, training_through_utc=fitted["training_through_utc"])
    return fits


def score_index_holdout_fixture(manifest, sealed, *, calendar):
    """Callback for evaluate_holdout_once. The caller supplies an independent fixture calendar."""
    if manifest["protocol"] != FIXTURE_PROTOCOL or len(manifest["experiments"]) != 1:
        raise ValueError("Unsupported index fixture evaluation protocol or cohort")
    if digest(sealed) != manifest["dataset_sha256"]:
        raise ValueError("Sealed fixture digest mismatch")
    key, = manifest["experiments"]
    report = read_strategy_experiment(key)
    spec = experiment_plan()["specification"]
    first, last = (date.fromisoformat(manifest[k]) for k in ("first_session", "last_session"))
    if first.isoformat() <= max(spec["sessions"]):
        raise ValueError("Holdout must follow every development session")
    timeline = _fixture_timeline(sealed, first, last, calendar)
    first_open = datetime.fromisoformat(timeline["events"][0]["start_utc"])
    rows_by_symbol = defaultdict(list)
    with localcontext(CALCULATION):
        fits = _frozen_fit(report, first_open)
        research = index_research_rows(timeline, spec["window_bars"], spec["horizon_minutes"])
        for row in research["rows"]:
            rows_by_symbol[row["session"], row["symbol"]].append(row)
        scores = {}
        for session in timeline["sessions"]:
            day = session["session"]
            scores[day] = {}
            for symbol, fit in fits.items():
                rows = rows_by_symbol[day, symbol]
                if not rows:
                    raise ValueError("No mature outcome after feature warmup in fixture session")
                scores[day][symbol] = {}
                for mode, sample in (("all_rows", rows), ("non_overlapping", list(non_overlapping_rows(rows)))):
                    errors = reference_errors([Decimal(r["realized_return"]) for r in sample], fit["prior_mean"])
                    scores[day][symbol][mode] = _score(sample, fit["groups"], errors)
    return {key: dict(evidence="SOFTWARE FIXTURE", decision="NO TRADE", entries_enabled=False,
                      fitted_fold=report["folds"][-1]["evaluation"], forecasts=fits, scores=scores,
                      rows_sha256=research["rows_sha256"], as_of_utc=timeline["as_of_utc"])}

"""Parameter sensitivity for a predeclared family on a pinned software fixture."""

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from .archive import json_digest
from .calendar import Session
from .history import SYMBOLS, _unique_keys
from .index_baseline import index_baseline
from .index_experiment import experiment_plan, score_sign_folds
from .index_outcomes import index_research_rows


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


def score_sensitivity_fixture():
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
    return dict(report, report_sha256=json_digest(report))

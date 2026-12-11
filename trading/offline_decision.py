"""As-of decisions for the registered index experiment on inspected development sessions."""

from datetime import datetime, timedelta
from decimal import Decimal, localcontext

from .archive import json_digest
from .calendar import load_calendar
from .catalog import replay_catalog_sessions
from .history import IST, SYMBOLS
from .index_experiment import _fit, _sign, experiment_plan
from .index_features import CALCULATION, fraction_text, index_relationships, index_returns, simple_return
from .index_outcomes import index_research_rows
from .policy import assess_minimum_lot


def market_regime(bars, relationships, sd_field, window):
    """Compare two adjacent, disjoint windows of completed same-session returns."""
    if len(bars) < 2 * window + 1:
        return dict(status="INSUFFICIENT DATA", required_closes=2 * window + 1)
    previous = relationships[-window - 1][sd_field]
    current = relationships[-1][sd_field]
    change = simple_return(Decimal(bars[-1]["close"]), Decimal(bars[-window - 1]["close"]))
    old, new = Decimal(previous), Decimal(current)
    move = Decimal(change)
    return dict(status="DESCRIPTIVE", window_bars=window, trailing_return=change,
                direction="up" if move > 0 else "down" if move < 0 else "flat",
                previous_return_sd=previous, current_return_sd=current,
                volatility="expanding" if new > old else "contracting" if new < old else "unchanged")


def offline_decision(root, as_of, *, lot_symbol=None, listing_root=None):
    if as_of.utcoffset() is None:
        raise ValueError("Decision cutoff must include a UTC offset")
    plan = experiment_plan()
    spec = plan["specification"]
    day = as_of.astimezone(IST).date()
    session = day.isoformat()
    if session not in spec["sessions"]:
        raise ValueError("Select an inspected development session in the registered experiment")
    lot_risk = assess_minimum_lot(None)
    if lot_symbol is not None:
        from .lot_evidence import archived_one_lot
        if listing_root is None:
            raise ValueError("One-lot inspection requires the dated listing archive")
        lot_risk = archived_one_lot(listing_root, lot_symbol, as_of)
    pins = {d: pin for d, pin in sorted(spec["sessions"].items()) if d <= session}
    timeline = replay_catalog_sessions(root, list(pins.values()), as_of,
                                       inventory_sha256=spec["archive_inventory_sha256"])
    if (timeline["bar_minutes"] != spec["bar_minutes"] or timeline["source"] != spec["source"]
            or [(s["session"], s["replay_id"]) for s in timeline["sessions"]] != list(pins.items())):
        raise ValueError("Decision inputs disagree with the registered development replays")
    today_count = timeline["sessions"][-1]["event_count"]
    split = len(timeline["events"]) - today_count
    prior_events, today_events = timeline["events"][:split], timeline["events"][split:]
    prior = dict(timeline, events=prior_events, event_count=split, events_sha256=json_digest(prior_events),
                 sessions=timeline["sessions"][:-1])
    today = dict(timeline, events=today_events, event_count=today_count, events_sha256=json_digest(today_events),
                 sessions=timeline["sessions"][-1:])
    window, horizon = spec["window_bars"], spec["horizon_minutes"]
    training = index_research_rows(prior, window, horizon)
    returns = index_returns(today)
    pairs = index_relationships(returns, window)["rows"]
    calendar_version, calendar = load_calendar(requested_day=day)
    end = datetime.combine(day, calendar[day].closes, IST)
    views = {}
    for name, symbol in SYMBOLS.items():
        bars = [r for r in returns["rows"] if r["symbol"] == symbol]
        sample = [r for r in training["rows"] if r["symbol"] == symbol]
        regime = market_regime(bars, pairs, name.lower() + "_return_sd", window)
        anchor = bars[-1]["available_at_utc"] if bars else None
        forecast = None
        if not bars or pairs[-1]["window_observations"] < window:
            reason = "awaiting completed feature window"
        elif not sample:
            reason = "no earlier development session for training"
        elif datetime.fromisoformat(anchor) + timedelta(minutes=horizon) > end:
            reason = "forecast horizon extends beyond session close"
        else:
            with localcontext(CALCULATION):
                mean = fraction_text(sum(Decimal(r["realized_return"]) for r in sample) / len(sample))
                groups = _fit(sample, spec["groups"], mean)
                sign = _sign(dict(features=bars[-1]))
                forecast = dict(anchor_sign=sign, group_training_rows=groups[sign]["training_rows"],
                                index_return=groups[sign]["forecast"], prior_mean=mean, zero_reference="0")
            reason = None
        views[symbol] = dict(anchor_available_at_utc=anchor, regime=regime, forecast=forecast, reason=reason,
                             training_rows=len(sample),
                             training_through_utc=sample[-1]["outcome_available_at_utc"] if sample else None)
    report = dict(format_version=2 if lot_symbol is not None else 1, session=session, as_of_utc=timeline["as_of_utc"],
                  evidence="DEVELOPMENT ONLY", availability=timeline["availability"], candidate=spec["experiment"],
                  specification_sha256=plan["specification_sha256"], horizon_minutes=horizon,
                  calendar_sha256=calendar_version, sessions=timeline["sessions"],
                  input_events_sha256=timeline["events_sha256"], training_rows_sha256=training["rows_sha256"],
                  indices=views, capabilities=dict(
                      index_closes="verified historical observations" if today_count else "no completed bar",
                      index_regime_and_forecast="derived research only", option_iv_and_greeks="provider estimates",
                      weekly_option_last_prices="conflicting", minute_volume_and_oi="restricted",
                      executable_option_quotes="missing", execution_eligible_inputs=False),
                  opportunity=dict(status="INSUFFICIENT DATA", expected_net_option_reward_inr=None,
                                   reason="executable option quotes, costs and slippage unavailable"),
                  minimum_lot_risk=lot_risk, qualification="candidate",
                  entry_blockers=["Stage 1 development", "candidate lacks Stage A qualification",
                                  "option execution costs and quotes unavailable", "no reconciled paper portfolio"],
                  decision="NO TRADE", entries_enabled=False)
    return dict(report, decision_sha256=json_digest(report))

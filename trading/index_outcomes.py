"""Realized, close-to-close price outcomes for offline forecast evaluation."""

from collections import defaultdict, deque
from datetime import datetime
from decimal import Decimal
from itertools import groupby

from .archive import json_digest
from .history import IST
from .index_features import index_relationships, index_returns, simple_return


def realized_index_returns(timeline, horizon_minutes):
    width = timeline["bar_minutes"]
    if type(horizon_minutes) is not int or not 1 <= horizon_minutes <= 180 or horizon_minutes % width:
        raise ValueError("Choose a horizon of 1 to 180 minutes made up of whole replay bars")
    steps = horizon_minutes // width
    rows = []

    def session(event):
        return datetime.fromisoformat(event["start_utc"]).astimezone(IST).date().isoformat()

    for day, daily_events in groupby(timeline["events"], key=session):
        history = defaultdict(lambda: deque(maxlen=steps + 1))
        for event in daily_events:
            symbol = event["symbol"]
            recent = history[symbol]
            if recent and recent[-1]["available_at_utc"] != event["start_utc"]:
                raise ValueError("Realized index outcomes require consecutive bars within each session")
            recent.append(event)
            if len(recent) == steps + 1:
                anchor = recent[0]
                rows.append(dict(session=day, symbol=symbol, anchor_available_at_utc=anchor["available_at_utc"],
                                 outcome_available_at_utc=event["available_at_utc"], anchor_close=anchor["close"],
                                 outcome_close=event["close"],
                                 realized_return=simple_return(Decimal(event["close"]), Decimal(anchor["close"]))))
    return dict(format_version=1, source=timeline["source"], sessions=timeline["sessions"],
                bar_minutes=width, horizon_minutes=horizon_minutes, as_of_utc=timeline["as_of_utc"],
                availability=timeline["availability"], input_events_sha256=timeline["events_sha256"],
                row_count=len(rows), rows_sha256=json_digest(rows), rows=rows,
                decision="NO TRADE", entries_enabled=False)


def index_research_rows(timeline, window_bars, horizon_minutes):
    """Pair features known at an anchor close with outcomes matured by the replay cutoff."""
    outcomes = realized_index_returns(timeline, horizon_minutes)
    returns = index_returns(timeline)
    relationships = index_relationships(returns, window_bars)
    by_symbol = {(r["session"], r["available_at_utc"], r["symbol"]): r["simple_return"] for r in returns["rows"]}
    by_time = {(r["session"], r["available_at_utc"]): r for r in relationships["rows"]}
    rows = []
    for outcome in outcomes["rows"]:
        session, anchor, symbol = outcome["session"], outcome["anchor_available_at_utc"], outcome["symbol"]
        pair = by_time[session, anchor]
        if pair["window_observations"] < window_bars:
            continue
        features = {field: pair[field] for field in ("bank_minus_nifty_return", "nifty_return_sd",
                                                     "banknifty_return_sd", "pearson_correlation")}
        features["simple_return"] = by_symbol[session, anchor, symbol]
        rows.append(dict(session=session, symbol=symbol, anchor_available_at_utc=anchor, features=features,
                         outcome_available_at_utc=outcome["outcome_available_at_utc"],
                         realized_return=outcome["realized_return"]))
    return dict(format_version=1, source=timeline["source"], sessions=timeline["sessions"],
                bar_minutes=timeline["bar_minutes"], as_of_utc=timeline["as_of_utc"], availability=timeline["availability"],
                window_bars=window_bars, horizon_minutes=horizon_minutes, input_events_sha256=timeline["events_sha256"],
                matured_outcomes=outcomes["row_count"], excluded_warmup=outcomes["row_count"] - len(rows),
                row_count=len(rows), rows_sha256=json_digest(rows), rows=rows, decision="NO TRADE", entries_enabled=False)

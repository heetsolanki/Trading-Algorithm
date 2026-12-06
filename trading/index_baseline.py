"""Expanding-session reference forecasts on verified, matured index research rows."""

from collections import defaultdict
from decimal import Decimal, localcontext

from .archive import json_digest
from .history import SYMBOLS
from .index_features import CALCULATION, fraction_text


def index_baseline(research):
    by_session = defaultdict(list)
    for row in research["rows"]:
        by_session[row["session"]].append(row)

    counts = dict.fromkeys(SYMBOLS.values(), 0)
    totals = dict.fromkeys(SYMBOLS.values(), Decimal(0))
    last_maturity = dict.fromkeys(SYMBOLS.values())
    folds = []
    scored_rows = 0
    with localcontext(CALCULATION):
        for session in research["sessions"]:  # Verified catalog order, one pin per date.
            if not session["event_count"]:
                continue
            day = session["session"]
            daily_rows = by_session[day]
            by_symbol = {}
            for symbol in SYMBOLS.values():
                rows = [r for r in daily_rows if r["symbol"] == symbol]
                outcomes = [Decimal(r["realized_return"]) for r in rows]
                forecast = fraction_text(totals[symbol] / counts[symbol]) if counts[symbol] else None
                mean_mae = zero_mae = None
                if forecast is not None and outcomes:
                    prediction = Decimal(forecast)
                    mean_mae = fraction_text(sum(abs(y - prediction) for y in outcomes) / len(outcomes))
                    zero_mae = fraction_text(sum(abs(y) for y in outcomes) / len(outcomes))
                    scored_rows += len(outcomes)
                by_symbol[symbol] = dict(training_rows=counts[symbol], training_through_utc=last_maturity[symbol],
                                         mean_forecast=forecast, eligible_outcomes=len(outcomes),
                                         mean_forecast_mae=mean_mae, zero_forecast_mae=zero_mae)
                # Incorporate this symbol's outcomes only after scoring its entire session.
                if rows:
                    totals[symbol] += sum(outcomes)
                    counts[symbol] += len(rows)
                    last_maturity[symbol] = rows[-1]["outcome_available_at_utc"]
            folds.append(dict(session=day, replay_id=session["replay_id"], rows_sha256=json_digest(daily_rows),
                              symbols=by_symbol))
    return dict(format_version=1, source=research["source"], sessions=research["sessions"],
                as_of_utc=research["as_of_utc"], availability=research["availability"],
                bar_minutes=research["bar_minutes"], window_bars=research["window_bars"],
                horizon_minutes=research["horizon_minutes"], research_rows_sha256=research["rows_sha256"],
                method="expanding prior-session mean and zero return", folds=folds,
                folds_sha256=json_digest(folds), scored_rows=scored_rows,
                evidence="DEVELOPMENT ONLY" if scored_rows else "INSUFFICIENT DATA",
                decision="NO TRADE", entries_enabled=False)

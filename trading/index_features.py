"""Descriptive price features computed from a verified, as-of index replay."""

from collections import defaultdict, deque
from datetime import datetime
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from itertools import groupby

from .archive import json_digest
from .history import IST, SYMBOLS


CALCULATION = Context(prec=80, rounding=ROUND_HALF_EVEN)
SCALE = Decimal("0.000000000001")


def fraction_text(value):
    rounded = value.quantize(SCALE)
    return format(rounded if rounded else abs(rounded), "f")


def simple_return(close, prior_close):
    if prior_close is None:
        return None
    with localcontext(CALCULATION):
        return fraction_text((close - prior_close) / prior_close)


def index_returns(timeline):
    previous = {}
    rows = []
    for event in timeline["events"]:
        symbol = event["symbol"]
        session = datetime.fromisoformat(event["start_utc"]).astimezone(IST).date().isoformat()
        prior = previous.get((session, symbol))
        close = Decimal(event["close"])
        value = None
        if prior is not None:
            prior_end, prior_close = prior
            if prior_end != event["start_utc"]:
                raise ValueError("Index return requires adjacent bars in the same session")
            value = simple_return(close, prior_close)
        rows.append(dict(session=session, symbol=symbol, start_utc=event["start_utc"],
                         available_at_utc=event["available_at_utc"], close=event["close"], simple_return=value))
        previous[session, symbol] = (event["available_at_utc"], close)
    return dict(format_version=1, source=timeline["source"], sessions=timeline["sessions"],
                bar_minutes=timeline["bar_minutes"], as_of_utc=timeline["as_of_utc"],
                availability=timeline["availability"], input_events_sha256=timeline["events_sha256"],
                row_count=len(rows), available_returns=sum(r["simple_return"] is not None for r in rows),
                rows_sha256=json_digest(rows), rows=rows, decision="NO TRADE", entries_enabled=False)


def index_realized_volatility(timeline):
    """Unannualized realized volatility over the visible portion of each index session."""
    by_series = defaultdict(list)
    for bar in timeline["events"]:
        day = datetime.fromisoformat(bar["start_utc"]).astimezone(IST).date().isoformat()
        by_series[day, bar["symbol"]].append(bar)
    rows = []
    with localcontext(CALCULATION):
        for (day, symbol), bars in sorted(by_series.items()):
            previous = Decimal(bars[0]["open"])
            end = bars[0]["start_utc"]
            variance = Decimal(0)
            for bar in bars:
                if bar["start_utc"] != end:
                    raise ValueError("Realized volatility requires adjacent session bars")
                close = Decimal(bar["close"])
                variance += (close / previous).ln() ** 2
                previous, end = close, bar["available_at_utc"]
            rows.append(dict(session=day, symbol=symbol, start_utc=bars[0]["start_utc"],
                             available_at_utc=end, observations=len(bars), realized_variance=fraction_text(variance),
                             realized_volatility=fraction_text(variance.sqrt())))
    return dict(format_version=1, source=timeline["source"], sessions=timeline["sessions"],
                bar_minutes=timeline["bar_minutes"], as_of_utc=timeline["as_of_utc"], availability=timeline["availability"],
                method="session open and successive completed closes, sum of squared log returns",
                annualized=False, input_events_sha256=timeline["events_sha256"], row_count=len(rows),
                rows_sha256=json_digest(rows), rows=rows, decision="NO TRADE", entries_enabled=False)


def index_relationships(returns, window):
    """Describe synchronized returns over trailing, complete same-session windows."""
    if type(window) is not int or window < 2:
        raise ValueError("Return window must contain at least two bars")
    rows = []
    pairs = deque()
    with localcontext(CALCULATION):
        for session, daily in groupby(returns["rows"], key=lambda r: r["session"]):
            pairs.clear()
            for end, group in groupby(daily, key=lambda r: r["available_at_utc"]):
                bars = list(group)
                values = {bar["symbol"]: bar["simple_return"] for bar in bars}
                if len(bars) != 2 or values.keys() != set(SYMBOLS.values()) or bars[0]["start_utc"] != bars[1]["start_utc"]:
                    raise ValueError("Cross-index features require one aligned bar from each index")
                spread = nifty_sd = bank_sd = correlation = None
                if None in values.values():
                    pairs.clear()
                else:
                    x, y = (Decimal(values[SYMBOLS[s]]) for s in ("NIFTY", "BANKNIFTY"))
                    spread = fraction_text(y - x)
                    pairs.append((x, y))
                    if len(pairs) > window:
                        pairs.popleft()
                    if len(pairs) == window:
                        mx = sum(a for a, _ in pairs) / window
                        my = sum(b for _, b in pairs) / window
                        xx = sum((a - mx)**2 for a, _ in pairs)
                        yy = sum((b - my)**2 for _, b in pairs)
                        nifty_sd = fraction_text((xx / (window - 1)).sqrt())
                        bank_sd = fraction_text((yy / (window - 1)).sqrt())
                        if xx and yy:
                            xy = sum((a - mx) * (b - my) for a, b in pairs)
                            correlation = fraction_text(xy / (xx * yy).sqrt())
                rows.append(dict(session=session, available_at_utc=end, bank_minus_nifty_return=spread,
                                 window_observations=len(pairs), nifty_return_sd=nifty_sd,
                                 banknifty_return_sd=bank_sd, pearson_correlation=correlation))
    return dict(format_version=1, source=returns["source"], sessions=returns["sessions"],
                bar_minutes=returns["bar_minutes"], as_of_utc=returns["as_of_utc"],
                availability=returns["availability"], input_returns_sha256=returns["rows_sha256"],
                window_bars=window, row_count=len(rows), rows_sha256=json_digest(rows), rows=rows,
                decision="NO TRADE", entries_enabled=False)

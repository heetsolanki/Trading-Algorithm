"""Session-local intervals derived from timestamped provider and operating-mode transitions."""

from datetime import date, datetime, time, timedelta

from .history import IST
from .schedule import NO_NEW_ENTRIES_AFTER, session_schedule


def operational_summary(events, day, as_of):
    day = date.fromisoformat(day)
    start = datetime.combine(day, time.min, IST)
    end = min(as_of, start + timedelta(days=1))
    schedule = session_schedule(day)
    entry_end = datetime.combine(day, NO_NEW_ENTRIES_AFTER, IST)
    down = set()
    mode = "shadow"
    cursor = start
    outages, blocked, visible, gate_intervals = [], [], [], []
    gate_reasons = []
    gate_session = None

    def interval(a, b):
        if b <= a:
            return
        if gate_reasons and gate_session == day.isoformat() and schedule.is_trading_day:
            first, last = max(a, schedule.open_dt()), min(b, entry_end)
            if first < last:
                gate_intervals.append(dict(start=first.isoformat(), end=last.isoformat(), reasons=gate_reasons,
                                           seconds=(last-first).total_seconds()))
        if not down:
            return
        outages.append(dict(start=a.isoformat(), end=b.isoformat(), providers=sorted(down),
                            seconds=(b-a).total_seconds()))
        if mode == "paper" and schedule.is_trading_day:
            a, b = max(a, schedule.open_dt()), min(b, entry_end)
            if a < b:
                blocked.append(dict(start=a.isoformat(), end=b.isoformat(), providers=sorted(down),
                                    seconds=(b-a).total_seconds()))

    for event in sorted(events, key=lambda e: e["at_utc"]):
        at = datetime.fromisoformat(event["at_utc"]).astimezone(IST)
        if at > end:
            break
        if at >= start:
            interval(cursor, at)
            cursor = at
            visible.append(event)
        mode = event["mode"]
        if event["kind"] == "outage":
            down.add(event["provider"])
        elif event["kind"] == "recovery":
            down.discard(event["provider"])
        elif event["kind"] == "entry_gate":
            gate_reasons, gate_session = event["reasons"], at.date().isoformat()
        elif event["kind"] == "mode":
            gate_reasons = ["pre_market_checks_required"] if mode == "paper" else ["mode_disables_entries"]
            gate_session = at.date().isoformat()
    interval(cursor, end)
    return dict(events=visible, outages=outages, provider_entry_blocks=blocked,
                open_outages=sorted(down), connection_failures=sum(e["kind"] == "outage" for e in visible),
                downtime_seconds=sum(i["seconds"] for i in outages),
                observed_entry_blocks=gate_intervals, observed_entry_block_seconds=sum(i["seconds"] for i in gate_intervals),
                provider_entry_block_seconds=sum(i["seconds"] for i in blocked))

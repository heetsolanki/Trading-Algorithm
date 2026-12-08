"""Reviewed NSE cash-session calendars and dated F&O schedule evidence."""

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

from .history import IST


CALENDAR_PATH = Path(__file__).with_name("data") / "nse_cash_sessions_v3.csv"
REVIEWED_SHA256 = "8e10dee371d595c3bdf2fdc4a72c6cfcf33936f02f9af6734294a46b8a1ba36d"
V1_PATH = CALENDAR_PATH.with_name("nse_cash_sessions_v1.csv")
V1_SHA256 = "de33d81f5080370744a43ba946f68c6cd7a1be64ae3f315b27b295b1bef8714b"
V2_SHA256 = "4e6ff959ce590e9018506870e30a3ef3d84d6200e1720efd5dbef4788e33a344"
PREVIOUS_CALENDARS = {V1_SHA256: V1_PATH, V2_SHA256: CALENDAR_PATH.with_name("nse_cash_sessions_v2.csv")}
NORMAL_HOURS = "https://betanseapi.nseindia.com/static/market-data/market-timings"
MARCH_FO_SCHEDULE = Path(__file__).with_name("data") / "nse_fo_schedule_2026_03.csv"
MARCH_FO_SHA256 = "3ae06c11fb3a49a7e18a9340e979a1b35ae83c071562bfb93e591796773007fe"
REFERENCES = {
    code: f"https://nsearchives.nseindia.com/content/circulars/{code}.pdf"
    for code in ("MSD73126", "CMTR72349", "CMTR71775", "CMPT72632")
}


@dataclass(frozen=True)
class Session:
    day: date
    kind: str
    opens: time | None
    closes: time | None
    circular: str

    def minutes(self):
        if self.kind == "holiday":
            return range(0)
        start = datetime.combine(self.day, self.opens, IST)
        end = datetime.combine(self.day, self.closes, IST)
        return range(int(start.timestamp()), int(end.timestamp()), 60)


def _read_calendar(path, expected_version):
    # Normalize platform line endings so the published data version is portable.
    data = path.read_bytes().replace(b"\r\n", b"\n")
    version = hashlib.sha256(data).hexdigest()
    if version != expected_version:
        raise ValueError("NSE calendar differs from the reviewed version")
    sessions = {}
    for row in csv.DictReader(io.StringIO(data.decode("ascii"))):
        day = date.fromisoformat(row["day_ist"])
        kind = row["kind"]
        opens = time.fromisoformat(row["open_ist"]) if row["open_ist"] else None
        closes = time.fromisoformat(row["close_ist"]) if row["close_ist"] else None
        if day in sessions or row["circular"] not in REFERENCES:
            raise ValueError("Ambiguous date or unknown NSE calendar source")
        if kind == "holiday":
            valid = opens is None and closes is None
        else:
            valid = kind in {"regular", "special"} and opens and closes and opens < closes
        if not valid:
            raise ValueError("Invalid NSE calendar interval")
        sessions[day] = Session(day, kind, opens, closes, row["circular"])
    return version, sessions


def load_calendar(*, requested_day=None, version=None):
    if version not in (None, REVIEWED_SHA256):
        for previous_version, path in PREVIOUS_CALENDARS.items():
            if version == previous_version:
                return _read_calendar(path, version)
        raise ValueError("Unknown reviewed NSE calendar version")
    current = _read_calendar(CALENDAR_PATH, REVIEWED_SHA256)
    if version is None and requested_day in current[1]:
        # Use the earliest matching reviewed schedule to preserve existing replay IDs.
        for previous_version, path in PREVIOUS_CALENDARS.items():
            previous = _read_calendar(path, previous_version)
            if previous[1].get(requested_day) == current[1][requested_day]:
                return previous
    return current


def _march_fo_settlements():
    data = MARCH_FO_SCHEDULE.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != MARCH_FO_SHA256:
        raise ValueError("March F&O schedule differs from the reviewed version")
    rows = csv.DictReader(io.StringIO(data.decode("ascii")))
    return {date.fromisoformat(r["trade_date"]): r["scheduled_settlement_date"] for r in rows}


def march_fo_phase(at):
    """Scheduled normal trading only, limited to the reviewed March 2026 F&O calendar."""
    if at.utcoffset() is None:
        raise ValueError("F&O session check requires a timezone-aware timestamp")
    local = at.astimezone(IST)
    day = local.date()
    if (day.year, day.month) != (2026, 3):
        return dict(session=day.isoformat(), phase="unverified")
    info = dict(session=day.isoformat(), schedule_sha256=MARCH_FO_SHA256)
    if day not in _march_fo_settlements():
        return dict(info, phase="non-trading day")
    opening = datetime.combine(day, time(9, 15), IST)
    closing = datetime.combine(day, time(15, 30), IST)
    phase = "before open" if local < opening else "open" if local < closing else "closed"
    return dict(info, phase=phase, open_ist=opening.isoformat(), close_ist=closing.isoformat(),
                hours_circular="NSE/FAOP/72352", dates_circular="NCL/CMPT/72614")


def march_fo_expiry_schedule(session_day, contract_expiry):
    """Use the February 3 NCL schedule and the actual expiry from the dated contract."""
    settlements = _march_fo_settlements()
    if session_day not in settlements or contract_expiry not in settlements or contract_expiry < session_day:
        raise ValueError("Session and unexpired contract must both be covered by the reviewed F&O schedule")
    return dict(calendar_days_to_expiry=(contract_expiry - session_day).days,
                scheduled_trade_dates_after_session_through_expiry=sum(session_day < d <= contract_expiry for d in settlements),
                is_expiry_session=session_day == contract_expiry,
                scheduled_settlement_for_expiry_trade_date=settlements[contract_expiry],
                schedule_circular="NCL/CMPT/72614", schedule_issue_date="2026-02-03", schedule_sha256=MARCH_FO_SHA256)


def describe(day, version, sessions):
    info = {"version": version, "day_ist": day.isoformat(), "segment": "NSE cash normal market"}
    session = sessions.get(day)
    if session is None:
        return dict(info, kind="unknown")
    sources = [REFERENCES[session.circular]]
    if session.kind == "regular":
        sources.append(NORMAL_HOURS)
    return dict(info, kind=session.kind, sources=sources,
                open_ist=session.opens.strftime("%H:%M") if session.opens else None,
                close_ist=session.closes.strftime("%H:%M") if session.closes else None,
                expected_minutes=len(session.minutes()))


def _ranges(minutes):
    """Compact sorted UTC minute starts into half-open intervals."""
    ranges = []
    for start in sorted(minutes):
        if ranges and ranges[-1][1] == start:
            ranges[-1][1] += 60
        else:
            ranges.append([start, start + 60])
    return ranges


def assess_minutes(session, starts):
    if session is None:
        return {"status": "calendar_unknown"}
    expected = set(session.minutes())
    observed = set(starts)
    missing = expected - observed
    extra = observed - expected
    status = "incomplete" if missing or extra else "complete"
    if session.kind == "holiday" and not observed:
        status = "closed"
    return dict(status=status, missing_epoch=_ranges(missing), unexpected_epoch=_ranges(extra))

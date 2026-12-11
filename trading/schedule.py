"""General NSE equity-derivatives session schedule and expiry utilities.

Complements trading.calendar (which preserves pinned historical CSV digests)
with operational session phase, square-off window, and expiry-day awareness.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .history import IST


REGULAR_OPEN = time(9, 15)
REGULAR_CLOSE = time(15, 30)
DEFAULT_SQUARE_OFF = time(15, 15)
NO_NEW_ENTRIES_AFTER = time(15, 0)

# Reviewed NSE trading holidays (cash & F&O normal market) from official circulars.
# Users can extend via var/config/nse_holidays.json without altering pinned March CSVs.
KNOWN_HOLIDAYS: dict[date, str] = {
    date(2025, 2, 26): "Mahashivratri (NSE 2025 circular FAOP65588)",
    date(2025, 3, 14): "Holi (NSE 2025 circular FAOP65588)",
    date(2025, 3, 31): "Id-Ul-Fitr (NSE 2025 circular FAOP65588)",
    date(2025, 4, 10): "Mahavir Jayanti (NSE 2025 circular FAOP65588)",
    date(2025, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti (NSE 2025 circular FAOP65588)",
    date(2025, 4, 18): "Good Friday (NSE 2025 circular FAOP65588)",
    date(2025, 5, 1): "Maharashtra Day (NSE 2025 circular FAOP65588)",
    date(2025, 8, 15): "Independence Day (NSE 2025 circular FAOP65588)",
    date(2025, 8, 27): "Ganesh Chaturthi (NSE 2025 circular FAOP65588)",
    date(2025, 10, 2): "Mahatma Gandhi Jayanti (NSE 2025 circular FAOP65588)",
    date(2025, 10, 21): "Diwali Laxmi Pujan (NSE 2025 circular FAOP65588)",
    date(2025, 10, 22): "Diwali Balipratipada (NSE 2025 circular FAOP65588)",
    date(2025, 11, 5): "Prakash Gurpurb Sri Guru Nanak Dev (NSE 2025 circular FAOP65588)",
    date(2025, 12, 25): "Christmas (NSE 2025 circular FAOP65588)",
    date(2026, 1, 26): "Republic Day (NSE 2026 circular CMTR71775)",
    date(2026, 3, 3): "Holi (NSE 2026 circular CMTR71775)",
    date(2026, 3, 26): "Shri Ram Navami (NSE 2026 circular CMTR71775)",
    date(2026, 3, 31): "Shri Mahavir Jayanti (NSE 2026 circular CMTR71775)",
    date(2026, 4, 3): "Good Friday (NSE 2026 circular CMTR71775)",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti (NSE 2026 circular CMTR71775)",
    date(2026, 5, 1): "Maharashtra Day (NSE 2026 circular CMTR71775)",
    date(2026, 5, 28): "Bakri Id (NSE 2026 circular CMTR71775)",
    date(2026, 6, 26): "Muharram (NSE 2026 circular CMTR71775)",
    date(2026, 9, 14): "Ganesh Chaturthi (NSE 2026 circular CMTR71775)",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti (NSE 2026 circular CMTR71775)",
    date(2026, 10, 20): "Dussehra (NSE 2026 circular CMTR71775)",
    date(2026, 11, 10): "Diwali Balipratipada (NSE 2026 circular CMTR71775)",
    date(2026, 11, 24): "Guru Nanak Jayanti (NSE 2026 circular CMTR71775)",
    date(2026, 12, 25): "Christmas (NSE 2026 circular CMTR71775)",
}

# Known special weekend trading sessions (e.g., Union Budget).
SPECIAL_SESSIONS: dict[date, tuple[time, time, str]] = {
    date(2026, 2, 1): (REGULAR_OPEN, REGULAR_CLOSE, "Sunday Budget Session (CMTR72349)"),
}


@dataclass(frozen=True)
class SessionSchedule:
    day: date
    is_trading_day: bool
    kind: str
    opens_ist: time | None
    closes_ist: time | None
    reason: str

    def open_dt(self) -> datetime | None:
        if not self.is_trading_day or self.opens_ist is None:
            return None
        return datetime.combine(self.day, self.opens_ist, IST)

    def close_dt(self) -> datetime | None:
        if not self.is_trading_day or self.closes_ist is None:
            return None
        return datetime.combine(self.day, self.closes_ist, IST)


def load_holiday_overrides(config_path: Path | None = None) -> dict[date, str]:
    holidays = dict(KNOWN_HOLIDAYS)
    path = config_path or Path("var/config/nse_holidays.json")
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                holidays[date.fromisoformat(k)] = str(v)
    return holidays


def session_schedule(day: date, *, holidays: dict[date, str] | None = None) -> SessionSchedule:
    holiday_map = holidays if holidays is not None else load_holiday_overrides()
    if day in SPECIAL_SESSIONS:
        opens, closes, reason = SPECIAL_SESSIONS[day]
        return SessionSchedule(day, True, "special", opens, closes, reason)
    if day in holiday_map:
        return SessionSchedule(day, False, "holiday", None, None, holiday_map[day])
    if day.weekday() >= 5:
        return SessionSchedule(day, False, "weekend", None, None, "Weekend")
    return SessionSchedule(day, True, "regular", REGULAR_OPEN, REGULAR_CLOSE, "Regular NSE F&O session")


def market_phase(at: datetime, *, square_off_at: time = DEFAULT_SQUARE_OFF,
                 entry_cutoff: time = NO_NEW_ENTRIES_AFTER,
                 holidays: dict[date, str] | None = None) -> dict:
    """Return operational market phase and intraday entry/exit permissions."""
    if at.utcoffset() is None:
        raise ValueError("Market phase check requires a timezone-aware timestamp")
    local = at.astimezone(IST)
    sched = session_schedule(local.date(), holidays=holidays)
    if not sched.is_trading_day:
        return {
            "session": sched.day.isoformat(),
            "is_trading_day": False,
            "phase": "non_trading_day",
            "reason": sched.reason,
            "entries_window_open": False,
            "square_off_required": False,
            "minutes_to_close": 0,
        }
    open_dt = sched.open_dt()
    close_dt = sched.close_dt()
    square_dt = datetime.combine(sched.day, square_off_at, IST)
    cutoff_dt = datetime.combine(sched.day, entry_cutoff, IST)
    pre_market_dt = open_dt - timedelta(minutes=15)

    if local < pre_market_dt:
        phase = "before_open"
    elif local < open_dt:
        phase = "pre_market"
    elif local < cutoff_dt:
        phase = "open"
    elif local < square_dt:
        phase = "late_session"
    elif local < close_dt:
        phase = "square_off_window"
    else:
        phase = "closed"

    minutes_to_close = max(0, int((close_dt - local).total_seconds() // 60)) if local < close_dt else 0
    return {
        "session": sched.day.isoformat(),
        "is_trading_day": True,
        "kind": sched.kind,
        "phase": phase,
        "reason": sched.reason,
        "open_ist": open_dt.isoformat(),
        "close_ist": close_dt.isoformat(),
        "entries_window_open": phase == "open",
        "square_off_required": phase in ("square_off_window", "closed"),
        "minutes_to_close": minutes_to_close,
    }


def trading_days_between(start_day: date, end_day: date, *, holidays: dict[date, str] | None = None) -> int:
    """Count scheduled NSE trading days strictly after start_day through end_day."""
    if end_day < start_day:
        return 0
    holiday_map = holidays if holidays is not None else load_holiday_overrides()
    count = 0
    cursor = start_day + timedelta(days=1)
    while cursor <= end_day:
        if session_schedule(cursor, holidays=holiday_map).is_trading_day:
            count += 1
        cursor += timedelta(days=1)
    return count

"""Single-contract FYERS expired-option access and field-availability probe."""

import json
import re
import tempfile
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path

from .archive import _write, digest, publish_directory
from .calendar import Session, assess_minutes
from .history import IST, HistoryError, _price, _unique_keys, decode_intraday_rows, decode_minute_rows, fetch_sdk_history


SYMBOL = "NSE:NIFTY25MAR23000CE"
DAY = date(2025, 3, 26)
SESSION = Session(DAY, "regular", time(9, 15), time(15, 30), "FAOP65588")
ENDPOINT = "https://api-t1.fyers.in/data/history/fno/expired/historical-data"
CORE = ["timestamp", "open", "high", "low", "close", "volume"]
OPTIONAL = {"open_interest", "implied_volatility", "delta", "gamma", "theta", "vega"}


def parameters(symbol=SYMBOL, day=DAY, resolution="1", *, session=None):
    if resolution == "5S":
        if session is None or session.day != day or not session.minutes() or not symbol.endswith(("CE", "PE")):
            raise ValueError("Closing-minute inspection requires a dated option session")
        start = session.minutes()[-1]
        return dict(symbol=symbol, resolution="5S", date_format="0", range_from=str(start),
                    range_to=str(start + 59), include_oi="0", include_greeks="0")
    if resolution not in ("1", "1D"):
        raise ValueError("Unsupported option candle resolution")
    future = symbol.endswith("FUT")
    if future and resolution != "1":
        raise ValueError("Only minute futures evidence is supported")
    return dict(symbol=symbol, range_from=day.isoformat(), range_to=day.isoformat(), resolution=resolution,
                date_format="1", include_oi="0" if future else "1",
                include_greeks="1" if resolution == "1" and not future else "0")


def inspect_response(raw, symbol=SYMBOL, session=SESSION, resolution="1"):
    try:
        payload = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
    except (ValueError, ArithmeticError, RecursionError):
        raise HistoryError("Invalid or ambiguous option JSON") from None
    if not isinstance(payload, dict):
        raise HistoryError("Expected a provider response object")
    status = payload.get("s")
    if status == "error":
        code = payload.get("code")
        return dict(quality="provider_error", provider_code=code if type(code) is int and -9999 <= code < 0 else None)
    if (status not in ("ok", "no_data") or payload.get("symbol") != symbol
            or payload.get("resolution") != resolution or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != 1 or ("code" in payload and payload["code"] != 200)):
        raise HistoryError("Option response status, contract, resolution or schema mismatch")
    if resolution == "1D":
        return _daily_report(payload, session.day)
    if resolution == "5S":
        return _closing_minute_report(payload, session)
    greeks_at = payload.get("greeks_at")
    if greeks_at not in (None, "candle_close"):
        raise HistoryError("Unrecognized option Greek timing")
    columns = payload.get("columns")
    if not isinstance(columns, list) or columns[:6] != CORE:
        raise HistoryError("Invalid core option columns")
    # FYERS documents both spellings for IV. Preserve the original in the receipt.
    extra = columns[6:]
    if any(type(name) is not str or name not in OPTIONAL | {"iv"} for name in extra):
        raise HistoryError("Unrecognized option column")
    canonical = ["implied_volatility" if name == "iv" else name for name in extra]
    if len(set(canonical)) != len(extra):
        raise HistoryError("Duplicate option column")
    rows = payload.get("candles")
    if not isinstance(rows, list) or len(rows) > 1440 or (status == "no_data" and rows):
        raise HistoryError("Invalid option candle array")
    nulls = dict.fromkeys(extra, 0)
    core_rows = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            raise HistoryError("Option candle width disagrees with columns")
        core_rows.append(row[:6])
        for name, value in zip(extra, row[6:]):
            if value is None:
                nulls[name] += 1
            elif name == "open_interest":
                if type(value) is not int or not 0 <= value < 2**63:
                    raise HistoryError("Invalid option open interest")
            elif type(value) not in (int, Decimal) or not Decimal(value).is_finite():
                raise HistoryError("Invalid option Greek or volatility")
    table, _ = decode_minute_rows(core_rows, session.day)
    starts = table["start_utc"].cast("int64").to_pylist()
    minute_check = assess_minutes(session, starts)
    if symbol.endswith("FUT") and extra:
        raise HistoryError("Unexpected optional fields in a futures price response")
    missing = [] if symbol.endswith("FUT") else sorted(OPTIONAL - set(canonical))
    quality = "observed"
    if not starts:
        quality = "empty"
    elif minute_check["status"] != "complete" or missing or any(n == len(rows) for n in nulls.values()):
        quality = "partial"
    return dict(quality=quality, provider_status=status, schema_version=1, greeks_at=greeks_at, columns=columns,
                missing_columns=missing, null_counts=nulls, rows=len(rows),
                first_epoch=starts[0] if starts else None, last_epoch=starts[-1] if starts else None,
                minute_check=minute_check)


def _closing_minute_report(payload, session):
    rows = payload.get("candles")
    if (payload.get("columns") != CORE or not isinstance(rows, list) or len(rows) > 12
            or (payload["s"] == "no_data" and rows)):
        raise HistoryError("Unexpected five-second closing-minute response")
    table, _ = decode_intraday_rows(rows, session.day, 5)
    start = session.minutes()[-1]
    expected = set(range(start, start + 60, 5))
    times = {r[0] for r in rows}
    if times - expected:
        raise HistoryError("Five-second candle outside the requested closing minute")
    missing = sorted(expected - times)
    result = dict(rows=len(rows), missing_epoch=missing,
                  quality="empty" if not rows else "partial" if missing else "observed")
    if not missing:
        result["ohlc"] = {k: str(value) for k, value in (
            ("open", table["open"][0].as_py()), ("high", max(table["high"].to_pylist())),
            ("low", min(table["low"].to_pylist())), ("close", table["close"][-1].as_py()))}
    return result


def _daily_report(payload, day):
    columns = payload.get("columns")
    rows = payload.get("candles")
    if columns not in (CORE, [*CORE, "open_interest"]) or not isinstance(rows, list) or len(rows) > 1:
        raise HistoryError("Expected one daily option candle with a documented column layout")
    if not rows:
        return dict(quality="empty", provider_status=payload["s"], columns=columns, rows=0)
    row = rows[0]
    if payload["s"] != "ok" or not isinstance(row, list) or len(row) != len(columns):
        raise HistoryError("Daily option row disagrees with status or columns")
    epoch, opening, high, low, close, volume = row[:6]
    day_start = int(datetime.combine(day, time.min, IST).timestamp())
    if type(epoch) is not int or not day_start <= epoch < day_start + 86400:
        raise HistoryError("Daily option timestamp outside requested Indian civil date")
    opening, high, low, close = map(_price, (opening, high, low, close))
    if not low <= min(opening, close) <= max(opening, close) <= high:
        raise HistoryError("Invalid daily option OHLC bounds")
    oi = row[6] if len(row) == 7 else None
    if (type(volume) is not int or not 0 <= volume < 2**63
            or (oi is not None and (type(oi) is not int or not 0 <= oi < 2**63))):
        raise HistoryError("Invalid daily quantity or open interest")
    return dict(quality="observed" if oi is not None else "partial", columns=columns, rows=1,
                epoch=epoch, open=str(opening), high=str(high), low=str(low), close=str(close),
                quantity=volume, open_interest=oi)


def _report(raw, symbol, session, resolution):
    try:
        return inspect_response(raw, symbol, session, resolution)
    except HistoryError as exc:
        return dict(quality="rejected", reason=str(exc))


def probe(root: Path, symbol=SYMBOL, session=SESSION, resolution="1"):
    request = parameters(symbol, session.day, resolution, session=session)
    raw = fetch_sdk_history(request, method="fno_historical_data")
    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=root))
    _write(stage / "response.bin", raw)
    kind = "expired_future_prices" if symbol.endswith("FUT") else "expired_option_probe"
    receipt = dict(format_version=1, kind=kind, source="FYERS", endpoint=ENDPOINT,
                   request=request, received_utc=datetime.now(timezone.utc).isoformat(),
                   raw_sha256=digest(raw), report=_report(raw, symbol, session, resolution))
    manifest = json.dumps(receipt, sort_keys=True, indent=2).encode()
    capture_id = digest(manifest)
    _write(stage / "manifest.json", manifest)
    publish_directory(stage, root / capture_id, delays=(0.05, 0.1, 0.2, 0.5))
    return read_verified_probe(root, capture_id, symbol, session, resolution)[0]


def read_verified_probe(root: Path, capture_id, symbol=SYMBOL, session=SESSION, resolution="1"):
    if not re.fullmatch(r"[0-9a-f]{64}", capture_id):
        raise ValueError("Expected a SHA-256 option capture ID")
    folder = root / capture_id
    manifest = (folder / "manifest.json").read_bytes()
    if digest(manifest) != capture_id:
        raise ValueError("Option manifest checksum mismatch")
    receipt = json.loads(manifest)
    raw = (folder / "response.bin").read_bytes()
    kind = "expired_future_prices" if symbol.endswith("FUT") else "expired_option_probe"
    if (receipt.get("source") != "FYERS" or receipt.get("endpoint") != ENDPOINT
            or receipt.get("format_version") != 1 or receipt.get("kind") != kind
            or receipt.get("request") != parameters(symbol, session.day, resolution, session=session)
            or receipt.get("raw_sha256") != digest(raw)
            or receipt.get("report") != _report(raw, symbol, session, resolution)):
        raise ValueError("Option capture failed verification")
    return dict(capture_id=capture_id, **receipt), raw


def verify_probe(root: Path, capture_id):
    receipt, _ = read_verified_probe(root, capture_id)
    return receipt

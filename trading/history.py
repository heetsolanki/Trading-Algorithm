"""One completed Indian civil date of underlying-index minute bars per request."""

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
from urllib.request import HTTPRedirectHandler

import pyarrow as pa


IST = timezone(timedelta(hours=5, minutes=30))
SYMBOLS = {"NIFTY": "NSE:NIFTY50-INDEX", "BANKNIFTY": "NSE:NIFTYBANK-INDEX"}
CAPTURE_LIMIT = 2 * 1024 * 1024
PRICE_TYPE = pa.decimal128(26, 8)
CANDLE_SCHEMA = pa.schema([
    ("start_utc", pa.timestamp("s", tz="UTC")),
    *((name, PRICE_TYPE) for name in ("open", "high", "low", "close")),
    ("volume", pa.int64()),
])


class HistoryError(ValueError):
    """A diagnostic safe to display without exposing provider credentials."""


@dataclass(frozen=True)
class HistoryRequest:
    underlying: str
    day: date

    def __post_init__(self):
        if self.underlying not in SYMBOLS:
            raise HistoryError("Unsupported underlying")
        if self.day >= datetime.now(IST).date():
            raise HistoryError("Select a completed Indian civil date")

    def parameters(self):
        day = self.day.isoformat()
        return dict(symbol=SYMBOLS[self.underlying], resolution="1", date_format="1",
                    range_from=day, range_to=day, cont_flag="0", oi_flag="0")


class _RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the Authorization header.


def _http_failure(status, headers, raw, endpoint="/data/history") -> str:
    message = f"FYERS returned HTTP {status}"
    if status not in (401, 403, 422):
        return message
    # Provider and intermediary bodies can echo request data. Emit only typed evidence.
    try:
        payload = json.loads(raw) if raw and len(raw) <= 8192 else None
    except (ValueError, RecursionError):
        payload = None
    code = payload.get("code") if isinstance(payload, dict) and payload.get("s") == "error" else None
    if status == 422:
        if type(code) is int and -9999 <= code < 0:
            message += f" (FYERS code {code})"
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            fields = sorted(data.keys() & {"symbol", "resolution", "range_from", "range_to", "date_format",
                                           "include_oi", "include_greeks", "oi_flag", "cont_flag"})
            if fields:
                message += ". Reported request fields: " + ", ".join(fields)
        return message
    if type(code) is not int or not -9999 <= code < 0:
        media = headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if media not in {"application/json", "text/html", "text/plain"}:
            media = "other/unspecified"
        if raw is None:
            shape = "read failed"
        elif not raw:
            shape = "empty"
        elif len(raw) > 8192:
            shape = "exceeds diagnostic limit"
        elif isinstance(payload, dict):
            shape = "JSON object"
        elif raw.lstrip().lower().startswith((b"<html", b"<!doctype html")):
            shape = "HTML"
        else:
            shape = "unrecognized"
        observed = datetime.now(timezone.utc).isoformat(timespec="seconds")
        evidence = [f"UTC={observed}", f"media={media}", f"body={shape}"]
        ray = headers.get("CF-Ray", "")
        if re.fullmatch(r"[0-9a-fA-F]{16,32}-[A-Z]{3}", ray):
            evidence.append(f"CF-Ray={ray}")
        if headers.get("cf-mitigated") == "challenge":
            evidence.append("Cloudflare challenge indicated")
        return (f"{message} without a recognized FYERS error code. "
                f"GET {endpoint} ({', '.join(evidence)}). Give this diagnostic to FYERS support.")
    message += f" (FYERS code {code})."
    if code in (-8, -15, -16, -17):
        return f"{message} Sign in again with the same Non-Trading App."
    if code == -403:
        if endpoint != "/data/history":
            return f"{message} Check expired F&O historical-data access for this app and account."
        return (f"{message} Check Historical Data under the Non-Trading App's Market Data permissions. "
                "After a permission change, sign in again to issue a fresh token.")
    return message


def fetch_history(query: HistoryRequest) -> bytes:
    return fetch_sdk_history(query.parameters(), method="history")


SDK_PATHS = {
    "history": "/data/history",
    "fno_historical_data": "/data/history/fno/expired/historical-data",
    "expiry_dates": "/data/history/fno/expired/expiry-dates",
    "history_underlying_symbols": "/data/history/fno/expired/underlying-symbols",
}


def fetch_sdk_history(parameters, *, method: str) -> bytes:
    endpoint = SDK_PATHS[method]  # Only the four read-only SDK methods above are reachable.
    from .config import load_project_env
    load_project_env(reload_if_changed=True)
    app_id = os.environ.get("FYERS_APP_ID", "").strip()
    token = os.environ.get("FYERS_ACCESS_TOKEN", "").strip()
    if not app_id or not token:
        raise HistoryError("FYERS_APP_ID and FYERS_ACCESS_TOKEN are required")
    if not all(value.isascii() and value.isprintable() for value in (app_id, token)):
        raise HistoryError("Invalid credential format")
    from fyers_apiv3 import fyersModel
    from requests.exceptions import RequestException

    log_dir = Path("var/logs/fyers")
    log_dir.mkdir(parents=True, exist_ok=True)
    client = fyersModel.FyersModel(client_id=app_id, token=token, is_async=False,
                                   log_level="CRITICAL", log_path=str(log_dir))
    # SDK 3.3.0 opens new files even when its process-wide loggers reuse their
    # existing handlers. Release only the unused handles on subsequent calls.
    for logger in (client.api_logger, client.request_logger):
        if logger.logger_handler not in logger.handlers:
            logger.logger_handler.close()
    body = None
    failure = "FYERS history request failed before a complete response"

    def capture(response, **kwargs):
        nonlocal body, failure
        status = response.status_code
        limit = CAPTURE_LIMIT if status == 200 else 8192
        data = bytearray()
        with response:
            try:
                for chunk in response.iter_content(chunk_size=8192):
                    data.extend(chunk[:limit + 1 - len(data)])
                    if len(data) > limit:
                        break
            except (OSError, RequestException):
                if status != 200:
                    failure = _http_failure(status, response.headers, None, endpoint)
                raise HistoryError(failure) from None
            if status != 200:
                failure = _http_failure(status, response.headers, bytes(data), endpoint)
                raise HistoryError(failure)
            if len(data) > limit:
                failure = "FYERS response exceeded the single-day capture limit"
                raise HistoryError(failure)
        # The SDK parses response.json() after this hook. Populate Requests' content
        # cache with the same bytes that the archive will hash and validate.
        body = bytes(data)
        response._content = body

    with client.service.session as session:
        session.get = partial(session.get, timeout=15, allow_redirects=False, stream=True)
        session.hooks["response"].append(capture)
        getattr(client, method)(data=parameters)
    # The SDK converts transport exceptions to dictionaries, including hook failures.
    if body is None:
        raise HistoryError(failure)
    return body


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise HistoryError("duplicate JSON field")
        result[key] = value
    return result


def _price(value):
    if type(value) not in (int, Decimal):
        raise HistoryError("non-numeric price")
    price = Decimal(value)
    if not price.is_finite() or price <= 0 or price.adjusted() >= 18:
        raise HistoryError("invalid candle price")
    if price.as_tuple().exponent < -8:
        raise HistoryError("price exceeds supported precision")
    return price


def decode_history(body: bytes, query: HistoryRequest):
    """Validate a whole response or reject it. Preserve all discontinuities."""
    try:
        payload = json.loads(body, parse_float=Decimal, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError, ArithmeticError):
        raise HistoryError("invalid or ambiguous JSON") from None
    if not isinstance(payload, dict) or payload.get("s") != "ok":
        raise HistoryError("provider did not report success")
    if "code" in payload and payload["code"] != 200:
        raise HistoryError("provider status and code disagree")
    return decode_minute_rows(payload.get("candles"), query.day)


def decode_minute_rows(rows, day):
    return decode_intraday_rows(rows, day, 60)


def decode_intraday_rows(rows, day, seconds):
    if seconds not in (5, 60):
        raise HistoryError("unsupported candle interval")
    if not isinstance(rows, list):
        raise HistoryError("missing candle array")
    if len(rows) > 86400 // seconds:
        raise HistoryError("too many minute candles for one civil date" if seconds == 60 else "too many five-second candles")
    records, gaps = [], []
    start = int(datetime.combine(day, datetime.min.time(), IST).timestamp())
    previous = None
    for row in rows:
        if not isinstance(row, list) or len(row) != 6:
            raise HistoryError("invalid candle layout")
        epoch, opening, high, low, close, volume = row
        if type(epoch) is not int or not start <= epoch < start + 86400 or epoch % seconds:
            raise HistoryError("timestamp outside requested minute grid" if seconds == 60 else "timestamp outside five-second grid")
        if previous is not None:
            if epoch <= previous:
                raise HistoryError("duplicate or unordered timestamp")
            if epoch - previous > seconds:
                gaps.append([previous + seconds, epoch])  # Half-open, epoch seconds.
        previous = epoch
        opening, high, low, close = map(_price, (opening, high, low, close))
        if not low <= min(opening, close) <= max(opening, close) <= high:
            raise HistoryError("inconsistent OHLC bounds")
        if type(volume) is not int or not 0 <= volume < 2**63:
            raise HistoryError("invalid volume")
        records.append(dict(start_utc=epoch, open=opening, high=high, low=low,
                            close=close, volume=volume))
    return pa.Table.from_pylist(records, schema=CANDLE_SCHEMA), gaps

"""One completed Indian civil date of underlying-index minute bars per request."""

import http.client
import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import pyarrow as pa


IST = timezone(timedelta(hours=5, minutes=30))
SYMBOLS = {"NIFTY": "NSE:NIFTY50-INDEX", "BANKNIFTY": "NSE:NIFTYBANK-INDEX"}
HISTORY_URL = "https://api-t1.fyers.in/data/history"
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


def _http_failure(error: HTTPError) -> str:
    message = f"FYERS returned HTTP {error.code}"
    if error.code not in (401, 403):
        return message
    # Provider and intermediary bodies can echo request data. Emit only typed evidence.
    try:
        raw = error.read(8193)
    except (OSError, http.client.HTTPException):
        raw = None
    try:
        payload = json.loads(raw) if raw and len(raw) <= 8192 else None
    except (ValueError, RecursionError):
        payload = None
    code = payload.get("code") if isinstance(payload, dict) and payload.get("s") == "error" else None
    if type(code) is not int or not -9999 <= code < 0:
        headers = error.headers or {}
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
                f"GET /data/history ({', '.join(evidence)}). Give this diagnostic to FYERS support.")
    message += f" (FYERS code {code})."
    if code in (-8, -15, -16, -17):
        return f"{message} Sign in again with the same Non-Trading App."
    if code == -403:
        return (f"{message} Check Historical Data under the Non-Trading App's Market Data permissions. "
                "After a permission change, sign in again to issue a fresh token.")
    return message


def fetch_history(query: HistoryRequest) -> bytes:
    app_id = os.environ.get("FYERS_APP_ID", "").strip()
    token = os.environ.get("FYERS_ACCESS_TOKEN", "").strip()
    if not app_id or not token:
        raise HistoryError("FYERS_APP_ID and FYERS_ACCESS_TOKEN are required")
    if not all(value.isascii() and value.isprintable() for value in (app_id, token)):
        raise HistoryError("Invalid credential format")
    request = Request(f"{HISTORY_URL}?{urlencode(query.parameters())}",
                      headers={"Authorization": f"{app_id}:{token}"})
    try:
        with build_opener(_RejectRedirect()).open(request, timeout=15) as response:
            if response.status != 200:
                raise HistoryError(f"FYERS returned HTTP {response.status}")
            # A single minute series for one date has at most 1440 records.
            limit = 2 * 1024 * 1024
            body = response.read(limit + 1)
            if len(body) > limit:
                raise HistoryError("FYERS response exceeded the single-day capture limit")
            return body
    except HTTPError as exc:
        with exc:
            raise HistoryError(_http_failure(exc)) from None
    except (URLError, OSError, http.client.HTTPException):
        raise HistoryError("FYERS history request failed before a complete response") from None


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
        raise HistoryError("invalid index price")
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
    rows = payload.get("candles")
    if not isinstance(rows, list):
        raise HistoryError("missing candle array")
    if len(rows) > 1440:
        raise HistoryError("too many minute candles for one civil date")
    records, gaps = [], []
    start = int(datetime.combine(query.day, datetime.min.time(), IST).timestamp())
    previous = None
    for row in rows:
        if not isinstance(row, list) or len(row) != 6:
            raise HistoryError("invalid candle layout")
        epoch, opening, high, low, close, volume = row
        if type(epoch) is not int or not start <= epoch < start + 86400 or epoch % 60:
            raise HistoryError("timestamp outside requested minute grid")
        if previous is not None:
            if epoch <= previous:
                raise HistoryError("duplicate or unordered timestamp")
            if epoch - previous > 60:
                gaps.append([previous + 60, epoch])  # Half-open, epoch seconds.
        previous = epoch
        opening, high, low, close = map(_price, (opening, high, low, close))
        if not low <= min(opening, close) <= max(opening, close) <= high:
            raise HistoryError("inconsistent OHLC bounds")
        if type(volume) is not int or not 0 <= volume < 2**63:
            raise HistoryError("invalid volume")
        records.append(dict(start_utc=epoch, open=opening, high=high, low=low,
                            close=close, volume=volume))
    return pa.Table.from_pylist(records, schema=CANDLE_SCHEMA), gaps

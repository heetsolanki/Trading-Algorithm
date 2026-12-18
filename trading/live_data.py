"""FYERS v3 read-only live market data adapter, rate limiter, and connectivity monitor.

Strictly read-only market data. Never imports or invokes any FYERS order endpoint.
"""

from __future__ import annotations

import json
import os
import math
import random
import ssl
from decimal import Decimal
from functools import partial
from threading import RLock
import time
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence

from requests.adapters import HTTPAdapter

from .archive import digest
from .config import fyers_credentials
from .execution import MegaBullExecutionError, MegaBullNetworkError, transport_category
from .history import IST, SYMBOLS, decode_minute_rows
from .indicators import Bar
from .policy import APPROVED_POLICY
from .schedule import market_phase, session_schedule


EXPIRED_FYERS_CODES = (-8, -15, -16, -17)


class _FyersDataAdapter(HTTPAdapter):
    """Use Windows' verified TLS roots for the FYERS data service, including local HTTPS inspection."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, ssl_context=ssl.create_default_context(), **kwargs)


class LiveDataError(ValueError):
    """Sanitized live market data or connectivity error."""

    def __init__(self, message: str, *, code: int | None = None):
        super().__init__(message)
        self.code = code


class RateLimiter:
    """Sliding-window rate limiter matching FYERS standard-plan limits (5/s, 50/min, 5000/day)."""

    def __init__(self, *, per_second: int = 4, per_minute: int = 45, per_day: int = 4500,
                 clock: Callable[[], float] = time.monotonic):
        self.per_second = per_second
        self.per_minute = per_minute
        self.per_day = per_day
        self._clock = clock
        self._sec_hits: deque[float] = deque()
        self._min_hits: deque[float] = deque()
        self._day_count = 0
        self._day_key = datetime.now(IST).date()

    def try_acquire(self) -> tuple[bool, str | None]:
        today = datetime.now(IST).date()
        if today != self._day_key:
            self._day_key = today
            self._day_count = 0
        now = self._clock()
        while self._sec_hits and now - self._sec_hits[0] >= 1.0:
            self._sec_hits.popleft()
        while self._min_hits and now - self._min_hits[0] >= 60.0:
            self._min_hits.popleft()

        if self._day_count >= self.per_day:
            return False, "daily_fyers_quota_guard"
        if len(self._min_hits) >= self.per_minute:
            return False, "per_minute_fyers_quota_guard"
        if len(self._sec_hits) >= self.per_second:
            return False, "per_second_fyers_quota_guard"

        self._sec_hits.append(now)
        self._min_hits.append(now)
        self._day_count += 1
        return True, None

    def status(self) -> dict:
        return {
            "day_ist": self._day_key.isoformat(),
            "daily_requests_used": self._day_count,
            "daily_guard_limit": self.per_day,
        }


class FyersLiveClient:
    """Read-only FYERS v3 live quotes, depth, option-chain, and profile client."""

    def __init__(
        self,
        app_id: str | None = None,
        access_token: str | None = None,
        *,
        sdk_client: Any = None,
        rate_limiter: RateLimiter | None = None,
        snapshot_dir: Path | None = None,
    ):
        self._managed = sdk_client is None and app_id is None and access_token is None
        self.lock = RLock()
        self._app_id = (app_id if app_id is not None else os.environ.get("FYERS_APP_ID", "")).strip()
        self._token = (access_token if access_token is not None else os.environ.get("FYERS_ACCESS_TOKEN", "")).strip()
        self._sdk = sdk_client
        self.rate_limiter = rate_limiter or RateLimiter()
        self.snapshot_dir = snapshot_dir
        self.last_success_utc: datetime | None = None
        self.consecutive_errors: int = 0
        self._read_after = 0.0
        self.credentials_changed_at = None
        self._cooldown_code = 429

    def refresh_credentials(self) -> bool:
        with self.lock:
            if not self._managed:
                return False
            pair = fyers_credentials()
            if pair == (self._app_id, self._token):
                return False
            if self._sdk is not None:
                self._sdk.service.session.close()
            self._sdk = None
            self._read_after = 0.0
            self.credentials_changed_at = datetime.now(timezone.utc)
            self.last_success_utc = None
            self.consecutive_errors = 0
            self._app_id, self._token = pair
            return True

    @property
    def has_credentials(self) -> bool:
        return bool(self._sdk is not None or (self._app_id and self._token))

    def _client(self):
        if self._sdk is not None:
            return self._sdk
        if not self._app_id or not self._token:
            raise LiveDataError("FYERS_APP_ID and FYERS_ACCESS_TOKEN are required for live data")
        from fyers_apiv3 import fyersModel

        log_dir = Path("var/logs/fyers")
        log_dir.mkdir(parents=True, exist_ok=True)
        client = fyersModel.FyersModel(
            client_id=self._app_id,
            token=self._token,
            is_async=False,
            log_level="CRITICAL",
            log_path=str(log_dir),
        )
        for logger in (client.api_logger, client.request_logger):
            if logger.logger_handler not in logger.handlers:
                logger.logger_handler.close()
        session = client.service.session
        if os.name == "nt" and not (os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")):
            session.mount("https://api-t1.fyers.in/", _FyersDataAdapter())
        session.get = partial(session.get, timeout=8, allow_redirects=False)
        self._sdk = client
        return client

    def _invoke(self, label: str, fn: Callable[[], dict]) -> dict:
        if time.monotonic() < self._read_after:
            raise LiveDataError(f"FYERS read cooldown (code={self._cooldown_code})", code=self._cooldown_code)
        allowed, reason = self.rate_limiter.try_acquire()
        if not allowed and reason == "per_second_fyers_quota_guard":
            time.sleep(1)
            allowed, reason = self.rate_limiter.try_acquire()
        if not allowed:
            raise LiveDataError(f"Rate limit guard triggered before {label}: {reason}")
        try:
            resp = fn()
        except Exception as exc:
            self.consecutive_errors += 1
            self._cooldown_code = None
            self._read_after = time.monotonic() + min(30, 2 ** min(self.consecutive_errors, 5)) + random.uniform(0, .5)
            raise LiveDataError(f"FYERS {label} request failed: {type(exc).__name__}") from None
        if not isinstance(resp, dict) or resp.get("s") != "ok":
            self.consecutive_errors += 1
            code = resp.get("code") if isinstance(resp, dict) else None
            code = code if type(code) is int else None
            if code in (429, -429, 401, -401, 403, -403, *EXPIRED_FYERS_CODES):
                self._cooldown_code = code
                self._read_after = time.monotonic() + 60
            raise LiveDataError(f"FYERS {label} rejected (code={code})", code=code if isinstance(code, int) else None)
        self.consecutive_errors = 0
        self.last_success_utc = datetime.now(timezone.utc)
        if self.snapshot_dir is not None and label != "history":
            self._save_snapshot(label, resp)
        return resp

    def _save_snapshot(self, label: str, payload: dict) -> str:
        assert self.snapshot_dir is not None
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(
            {
                "received_utc": datetime.now(timezone.utc).isoformat(),
                "endpoint": label,
                "payload": payload,
            },
            sort_keys=True,
        ).encode("utf-8")
        if any(len(s) >= 8 and s.encode() in raw for s in (self._token, self._app_id)):
            raise LiveDataError("Credential echo rejected")
        key = digest(raw)
        path = self.snapshot_dir / f"{label}_{key[:16]}.json"
        if not path.exists():
            temp = path.with_suffix(".pending")
            temp.write_bytes(raw)
            temp.replace(path)
        return key

    def completed_bars(self, underlying: str, at: datetime) -> list[Bar]:
        """Validate the current session through the last closed minute, including warm-up."""
        day = at.astimezone(IST).date()
        schedule = session_schedule(day)
        if not schedule.is_trading_day:
            return []
        end = min(at.replace(second=0, microsecond=0), schedule.close_dt())
        if end <= schedule.open_dt():
            return []
        query = dict(symbol=SYMBOLS[underlying], resolution="1", date_format="1",
                     range_from=day.isoformat(), range_to=day.isoformat(), cont_flag="0", oi_flag="0")
        data = self._invoke("history", lambda: self._client().history(data=query))
        raw_candles = data.get("candles")
        if not isinstance(raw_candles, list):
            raise LiveDataError(f"{underlying} missing candle array in FYERS history response")
        rows = json.loads(json.dumps(raw_candles), parse_float=Decimal)
        # Never admit the forming candle, even when FYERS includes it in the response.
        rows = [r for r in rows if schedule.open_dt().timestamp() <= r[0] < end.timestamp()]
        table, gaps = decode_minute_rows(rows, day)
        if gaps or len(rows) != (end - schedule.open_dt()) // timedelta(minutes=1):
            raise LiveDataError(f"{underlying} incomplete or stale minute history")
        return [Bar(r["start_utc"], r["start_utc"] + timedelta(minutes=1),
                    float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), r["volume"])
                for r in table.to_pylist()]

    def _depth_candidates(self, rows: list[dict], underlying: str, spot: float) -> list[dict]:
        """Select the nearest strike plus at most one risk-budget-compatible strike per side."""
        nearest = min(rows, key=lambda c: abs(float(c["strike"]) - spot))
        picks = [nearest]
        lot_size = 65 if underlying == "NIFTY" else 30
        max_ask = max(15.0, float(APPROVED_POLICY.planned_trade_risk_inr - 65) / (0.25 * lot_size))
        try:
            nearest_ask = float(nearest.get("ask") or 0)
        except (TypeError, ValueError):
            nearest_ask = 0.0
        if nearest_ask <= 0 or nearest_ask > max_ask:
            affordable = []
            for row in rows:
                if row is nearest:
                    continue
                try:
                    bid = float(row.get("bid") or 0)
                    ask = float(row.get("ask") or 0)
                    strike = float(row.get("strike") or 0)
                except (TypeError, ValueError):
                    continue
                if 12.0 <= ask <= max_ask and 0 < bid <= ask and strike > 0:
                    mid = 0.5 * (bid + ask)
                    if mid > 0 and (ask - bid) / mid <= 0.03:
                        affordable.append(row)
            if affordable:
                picks.append(min(affordable, key=lambda c: abs(float(c["strike"]) - spot)))
        return picks

    def executable_chain(self, underlying: str, spot: float) -> dict:
        chain = self.get_option_chain(underlying, strikecount=12)
        # The chain feed may omit sizes. Only use actual book levels for those contracts.
        for side in ("CE", "PE"):
            rows = [c for c in chain["contracts"] if c["side"] == side and c.get("symbol")
                    and c["symbol"].startswith("NSE:" + underlying) and c["symbol"].endswith(side)]
            if not rows:
                raise LiveDataError(f"{underlying} missing {side} chain")
            for pick in self._depth_candidates(rows, underlying, spot):
                if not pick.get("ask_qty") or not pick.get("bid_qty"):
                    depth = self.get_depth(pick["symbol"])
                    for key in ("bid", "ask", "bid_qty", "ask_qty", "observed_at_utc"):
                        pick[key] = depth[key]
        chain["contracts"] = [c for c in chain["contracts"] if executable_quote(c, underlying)]
        if {c["side"] for c in chain["contracts"]} != {"CE", "PE"}:
            raise LiveDataError(f"{underlying} incomplete CE/PE depth")
        if len({c["symbol"] for c in chain["contracts"]}) != len(chain["contracts"]):
            raise LiveDataError(f"{underlying} duplicate option contract")
        return chain

    def verify_connection(self) -> dict:
        """Verify FYERS connectivity and token validity with a read-only market data request."""
        symbol = SYMBOLS["NIFTY"]
        quotes = self.get_quotes([symbol])
        row = quotes.get(symbol)
        if not row or type(row.get("ltp")) not in (int, float) or not 0 < row["ltp"] < math.inf:
            raise LiveDataError("FYERS market data check returned no NIFTY quote")
        return {
            "connected": True,
            "verified_via": "quotes",
            "symbol": symbol,
            "ltp": row.get("ltp"),
            "checked_utc": datetime.now(timezone.utc).isoformat(),
        }

    def get_quotes(self, symbols: Sequence[str]) -> dict[str, dict]:
        if not symbols or len(symbols) > 50:
            raise LiveDataError("FYERS quotes supports 1 to 50 symbols per call")
        client = self._client()
        resp = self._invoke("quotes", lambda: client.quotes(data={"symbols": ",".join(symbols)}))
        out: dict[str, dict] = {}
        for row in resp.get("d", []):
            sym = row.get("n")
            v = row.get("v") or {}
            if not sym:
                continue
            out[sym] = {
                "symbol": sym,
                "ltp": v.get("lp"),
                "open": v.get("open_price"),
                "high": v.get("high_price"),
                "low": v.get("low_price"),
                "prev_close": v.get("prev_close_price"),
                "bid": v.get("bid"),
                "ask": v.get("ask"),
                "volume": v.get("volume"),
                "trade_time_epoch": v.get("tt"),
                "observed_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        return out

    def get_depth(self, symbol: str) -> dict:
        client = self._client()
        resp = self._invoke("depth", lambda: client.depth(data={"symbol": symbol, "ohlcv_flag": "1"}))
        d = (resp.get("d") or {}).get(symbol) or {}
        bids = d.get("bids") or []
        asks = d.get("ask") or []
        best_bid = bids[0] if bids else {}
        best_ask = asks[0] if asks else {}
        return {
            "symbol": symbol,
            "ltp": d.get("ltp"),
            "bid": best_bid.get("price"),
            "bid_qty": best_bid.get("volume"),
            "ask": best_ask.get("price"),
            "ask_qty": best_ask.get("volume"),
            "total_buy_qty": d.get("totalbuyqty"),
            "total_sell_qty": d.get("totalsellqty"),
            "oi": d.get("oi"),
            "prev_oi": d.get("pdoi"),
            "observed_at_utc": self.last_success_utc.isoformat(),
        }

    def get_option_chain(self, underlying: str, *, strikecount: int = 10) -> dict:
        if underlying not in SYMBOLS:
            raise LiveDataError("Unsupported underlying for option chain")
        sym = SYMBOLS[underlying]
        client = self._client()
        resp = self._invoke(
            f"optionchain_{underlying}",
            lambda: client.optionchain(data={"symbol": sym, "strikecount": min(max(1, strikecount), 50), "timestamp": ""}),
        )
        data = resp.get("data") or {}
        contracts: list[dict] = []
        for item in data.get("optionsChain", []):
            opt_type = item.get("option_type")
            if opt_type not in ("CE", "PE"):
                continue
            oi_val = item.get("oi")
            oich_val = item.get("oich")
            prev_oi = (int(oi_val) - int(oich_val)) if (oi_val is not None and oich_val is not None) else None
            contracts.append({
                "symbol": item.get("symbol"),
                "strike": item.get("strike_price"),
                "side": opt_type,
                "ltp": item.get("ltp"),
                "bid": item.get("bid"),
                "ask": item.get("ask"),
                "bid_qty": item.get("bidQty") or item.get("bid_qty"),
                "ask_qty": item.get("askQty") or item.get("ask_qty"),
                "oi": oi_val,
                "prev_oi": prev_oi,
                "volume": item.get("volume"),
                "fy_token": item.get("fyToken"),
            })
        return {
            "underlying": underlying,
            "index_symbol": sym,
            "spot": data.get("underlyingValue") or data.get("spot"),
            "indiavix": data.get("indiavixData"),
            "expiry_dates": data.get("expiryData", []),
            "contracts": contracts,
            "observed_at_utc": self.last_success_utc.isoformat(),
        }


def executable_quote(row: dict, underlying: str) -> bool:
    try:
        symbol = row["symbol"]
        return (not row.get("is_proxy") and row["side"] in ("CE", "PE")
                and symbol.startswith("NSE:" + underlying) and symbol.endswith(row["side"])
                and 0 < float(row["strike"]) < math.inf
                and 0 < float(row["bid"]) <= float(row["ask"]) < math.inf
                and all(type(row[k]) is int and row[k] > 0 for k in ("bid_qty", "ask_qty")))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False


def read_megabull_account(megabull_client, *, on_read=None):
    """Return sanitized health and the two private reads used for reconciliation."""
    orders = positions = None
    mb_status = {
        "configured": False,
        "connected": False,
        "status": "missing_credentials",
        "error": "MEGABULL_API_KEY not configured",
    }
    if megabull_client is not None:
        mb_status["configured"] = True
        for attempt in range(1, 4):
            mb_status["attempts"] = attempt
            operation = "orders"
            try:
                if on_read:
                    on_read(operation, attempt)
                orders = megabull_client.get_orders()
                operation = "positions"
                if on_read:
                    on_read(operation, attempt)
                positions = megabull_client.get_positions()
            except Exception as exc:
                status = getattr(exc, "http_status", None)
                status = status if type(status) is int and 100 <= status <= 599 else None
                category = exc.category if isinstance(exc, MegaBullNetworkError) else transport_category(exc)
                if status:
                    category = "http"
                elif isinstance(exc, MegaBullExecutionError) and not isinstance(exc, MegaBullNetworkError):
                    category = "invalid_response"
                transient = status in (500, 502, 503, 504) or category in (
                    "timeout", "dns", "reset", "connection", "network", "protocol", "incomplete_response")
                mb_status.update(operation=operation, category=category, http_status=status)
                if transient and attempt < 3:
                    time.sleep(0.5 * 2 ** (attempt - 1) + random.uniform(0, 0.25))
                    continue
                state = {401: "auth_failed", 402: "access_denied", 403: "access_denied", 429: "rate_limited"}.get(status)
                detail = f"HTTP {status}" if status else category
                advice = ("Verify the monthly API key and restart after renewal." if status == 401 else
                          "Check paper account access and connectivity.")
                mb_status.update(status=state or ("internal_error" if category == "internal" else "unreachable"),
                                 error=f"MegaBull {operation} read failed ({detail}, attempt {attempt}). {advice}")
                break
            if (not isinstance(orders, dict) or not isinstance(positions, list)
                    or any(not isinstance(orders.get(k), list) for k in ("open", "executed"))
                    or any(not isinstance(p, dict) or type(p.get("qty")) is not int for p in positions)
                    or any(not isinstance(o, dict) or type(o.get("id")) is not int or o["id"] <= 0
                           for o in orders["open"] + orders["executed"])):
                mb_status.update(status="unrecognized_response", error="MegaBull read-only response format unrecognized")
            else:
                mb_status.update(
                    connected=True,
                    status="connected",
                    error=None,
                    verified_via="readonly_orders_and_positions",
                    open_orders=len(orders.get("open", [])),
                    positions=len(positions),
                )
            break

    return mb_status, (orders, positions)


def check_connectivity(
    fyers_client: FyersLiveClient | None = None,
    megabull_client: Any = None,
    *,
    now: datetime | None = None,
) -> dict:
    """Check FYERS and MegaBull connectivity independently without submitting orders."""
    checked_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    mkt = market_phase(checked_at)

    fyers_status = {
        "configured": False,
        "connected": False,
        "status": "missing_credentials",
        "token_expired": False,
        "error": "FYERS_APP_ID and FYERS_ACCESS_TOKEN not configured",
    }
    if fyers_client is not None and fyers_client.has_credentials:
        fyers_status["configured"] = True
        try:
            with fyers_client.lock:
                info = fyers_client.verify_connection()
            fyers_status.update(
                connected=True,
                status="connected",
                token_expired=False,
                error=None,
                verified_via=info.get("verified_via"),
                symbol=info.get("symbol"),
                ltp=info.get("ltp"),
            )
        except LiveDataError as exc:
            code = getattr(exc, "code", None)
            fyers_status.update(code=code, operation="quotes")
            if code in (*EXPIRED_FYERS_CODES, 401, -401):
                fyers_status.update(
                    status="token_expired",
                    token_expired=True,
                    error=f"FYERS token expired or invalid (code={code}). Re-authenticate with Connect-Fyers.ps1.",
                )
            elif code in (-429, 429):
                fyers_status.update(status="rate_limited", error="FYERS rate limited. Read cooldown active.")
            elif code in (-403, 403):
                fyers_status.update(
                    status="permission_denied",
                    error="FYERS market-data permission denied (code=-403).",
                )
            else:
                detail = f" (code={code})" if type(code) is int else ""
                fyers_status.update(status="unreachable", error=f"FYERS NIFTY quote check failed{detail}.")
        except Exception:
            fyers_status.update(status="unreachable", error="FYERS read-only check failed")

    mb_status, _ = read_megabull_account(megabull_client)

    return {
        "checked_utc": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
        "market_status": {
            "phase": mkt["phase"],
            "is_trading_day": mkt["is_trading_day"],
            "reason": mkt["reason"],
            "entries_window_open": mkt["entries_window_open"],
        },
        "fyers": fyers_status,
        "megabull": mb_status,
        "ready_for_shadow": fyers_status["connected"],
        "ready_for_paper": fyers_status["connected"] and mb_status["connected"],
    }

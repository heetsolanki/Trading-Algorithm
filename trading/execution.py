"""MegaBull Paper Execution Engine, Idempotent Order Lifecycle, and Exit Manager.

Strictly isolated to api.megabull.in paper execution. Contains ZERO live brokerage endpoints.
"""

from __future__ import annotations

import csv
import io
import http.client
import json
import math
import os
import random
import re
import socket
import ssl
import time
import uuid
from functools import wraps
from threading import RLock
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from .archive import digest, json_digest
from .costs import CostSchedule, DEFAULT_COST_SCHEDULE, leg_charges, build_costed_long_lot
from .history import IST, _unique_keys
from .policy import APPROVED_POLICY, OPTION_TICK, assess_long_position, remaining_limits
from .schedule import market_phase


MEGABULL_HOST = "api.megabull.in"
LIMIT = 8 * 1024 * 1024
CSV_HOST = "megabull-open.s3.us-east-1.amazonaws.com"
CSV_PATHS = ("/Instrument.csv", "/Instrument-prod.csv", "/Instrument-default.csv")
CSV_LIMIT = 64 * 1024 * 1024
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


class MegaBullExecutionError(ValueError):
    """Sanitized MegaBull API or execution safety failure."""

    def __init__(self, message: str, *, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


class MegaBullNetworkError(MegaBullExecutionError):
    """A read may be retried after a transport failure."""

    def __init__(self, message, category="incomplete_response"):
        super().__init__(message)
        self.category = category


def transport_category(exc):
    for kind, category in ((socket.gaierror, "dns"), (ssl.SSLError, "tls"), (TimeoutError, "timeout"),
                           (ConnectionResetError, "reset"), (ConnectionError, "connection"),
                           (http.client.HTTPException, "protocol"), (OSError, "network")):
        if isinstance(exc, kind):
            return category
    return "internal"


def _instrument_map(raw: bytes, contracts: dict) -> dict[str, str]:
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    required = {"tradingSymbol", "instrumentName", "instrumentToken"}
    fields = rows.fieldnames or []
    if not required.issubset(fields) or len(fields) != len(set(fields)):
        raise MegaBullExecutionError("MegaBull CSV requires unique tradingSymbol, instrumentName and instrumentToken columns.")
    tokens = {}
    seen_tokens = set()
    for row in rows:
        if None in row or None in row.values() or any(not row[k].strip() for k in required):
            raise MegaBullExecutionError(f"Incomplete MegaBull CSV record {rows.line_num}. Check the provider file.")
        symbol, name, token = (row[k] for k in ("tradingSymbol", "instrumentName", "instrumentToken"))
        if not re.fullmatch(r"[1-9][0-9]*", token) or token in seen_tokens:
            raise MegaBullExecutionError(f"Invalid or repeated instrumentToken at MegaBull CSV record {rows.line_num}.")
        seen_tokens.add(token)
        ticker = "NSE:" + symbol
        if ticker not in contracts:
            continue
        spec = contracts[ticker]
        expiry = date.fromisoformat(spec["expiry"])
        month = MONTHS[expiry.month - 1]
        identity = re.fullmatch(r"(BANKNIFTY|NIFTY) ([0-9]{2}) ([A-Z]{3}) ([0-9]+(?:\.[0-9]+)?) (CE|PE)", name)
        if identity:
            root, day, month_name, strike, side = identity.groups()
            prefix = f"{root}{expiry.year % 100:02}"
            weekly = f"{'123456789OND'[expiry.month - 1]}{expiry.day:02}"
            if (day == f"{expiry.day:02}" and month_name == month
                    and Decimal(strike) == Decimal(str(spec["strike"]))
                    and symbol in (prefix + month + strike + side, prefix + weekly + strike + side)):
                if ticker in tokens:
                    raise MegaBullExecutionError(f"Duplicate option symbol at MegaBull CSV record {rows.line_num}.")
                tokens[ticker] = token
                continue
        raise MegaBullExecutionError(f"Option identity disagrees with FYERS at MegaBull CSV record {rows.line_num}. Check both masters.")
    if not tokens:
        raise MegaBullExecutionError("No exact NIFTY or BANKNIFTY option overlap. Check the session FYERS master and MegaBull CSV.")
    return tokens


def _http_request(method: str, path: str, key: str, body: dict | list | None = None) -> tuple[int, bytes]:
    payload_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
    headers = {"api-key": key, "Accept": "application/json"}
    if payload_bytes is not None:
        headers["Content-Type"] = "application/json"

    conn = http.client.HTTPSConnection(MEGABULL_HOST, timeout=6 if method == "GET" else 15)
    try:
        conn.request(method, path, body=payload_bytes, headers=headers)
        resp = conn.getresponse()
        length = resp.length
        raw = resp.read(LIMIT + 1)
        if len(raw) > LIMIT or key.encode("ascii") in raw:
            raise MegaBullExecutionError("MegaBull response exceeded size limit or echoed credentials")
        if length is not None and length != len(raw):
            raise MegaBullNetworkError("Incomplete MegaBull API response")
        return resp.status, raw
    except (OSError, http.client.HTTPException) as exc:
        category = transport_category(exc)
        raise MegaBullNetworkError(f"MegaBull {method} transport failure ({category})", category) from None
    finally:
        conn.close()


class MegaBullClient:
    """Verified MegaBull REST API client (strictly paper-trading host api.megabull.in)."""

    def __init__(self, api_key: str | None = None, *, transport: Callable[[str, str, str, Any], tuple[int, bytes]] | None = None):
        key = api_key if api_key is not None else os.environ.get("MEGABULL_API_KEY", "")
        if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
            raise MegaBullExecutionError("Set MEGABULL_API_KEY before running paper execution")
        self._key = key
        self._transport = transport or _http_request
        self._read_after = 0.0

    def _call(self, method: str, path: str, body: dict | list | None = None) -> Any:
        if method == "GET" and time.monotonic() < self._read_after:
            raise MegaBullExecutionError("MegaBull HTTP 429 read cooldown", http_status=429)
        status, raw = self._transport(method, path, self._key, body)
        if status == 429:
            self._read_after = time.monotonic() + 60
        if status < 200 or status >= 300:
            reason = f"MegaBull {method} {path} returned HTTP {status}"
            if status == 401:
                reason += ". Verify the monthly API key and restart after renewal."
            raise MegaBullExecutionError(reason, http_status=status)
        try:
            return json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError, ArithmeticError):
            raise MegaBullExecutionError(f"MegaBull {method} {path} returned invalid JSON") from None

    def instrument_tokens(self, contracts: dict) -> dict[str, str]:
        """Retry only the two idempotent reads. No order operation uses this loop."""
        for attempt in range(1, 4):
            try:
                raw = self._download_instruments()
                return _instrument_map(raw, contracts)
            except (UnicodeError, csv.Error):
                raise MegaBullExecutionError("Malformed MegaBull CSV. Verify UTF-8 encoding and CSV quoting.") from None
            except (OSError, http.client.HTTPException, MegaBullNetworkError):
                cause = "Network or incomplete response. Check connectivity to MegaBull and its CSV host."
            except MegaBullExecutionError as exc:
                if exc.http_status not in (500, 502, 503, 504):
                    raise
                cause = f"{exc}. The provider may be generating its instrument CSV."
            if attempt == 3:
                raise MegaBullNetworkError(f"{cause} Three read attempts exhausted. Automatic recheck after cooldown.") from None
            time.sleep(2 ** (attempt - 1) + random.uniform(0, 0.25))

    def _download_instruments(self) -> bytes:
        doc = self._call("GET", "/api/marketwatch/instruments")
        if not isinstance(doc, dict) or not isinstance(doc.get("downloadUrl"), str):
            raise MegaBullExecutionError("MegaBull instrument response is missing a string downloadUrl. Check the API schema.")
        path = next((p for p in CSV_PATHS if doc["downloadUrl"] == f"https://{CSV_HOST}{p}"), None)
        if path is None:
            raise MegaBullExecutionError("MegaBull downloadUrl is outside verified HTTPS instrument URLs. Verify the provider source.")
        # A separate public request must never carry the paper account key or follow redirects.
        conn = http.client.HTTPSConnection(CSV_HOST, timeout=10)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            if response.status != 200:
                raise MegaBullExecutionError(f"MegaBull CSV {path} returned HTTP {response.status}", http_status=response.status)
            length = response.length
            raw = response.read(CSV_LIMIT + 1)
            if len(raw) > CSV_LIMIT:
                raise MegaBullExecutionError("MegaBull CSV exceeds the 64 MiB download limit.")
            if length is not None and length != len(raw):
                raise MegaBullNetworkError("Incomplete MegaBull CSV download.")
            return raw
        finally:
            conn.close()

    def get_user(self) -> dict:
        return self._call("GET", "/api/user/my")

    def get_orders(self) -> dict:
        return self._call("GET", "/api/order/my")

    def day_report(self, session):
        return self._call("GET", "/api/report/monthly/day/" + date.fromisoformat(session).isoformat())

    def get_positions(self) -> list[dict]:
        return self._call("GET", "/api/position/my")

    @staticmethod
    def _order_payload(
        *,
        instrument_token: str,
        qty: int,
        side: str,
        duration: str = "MIS",
        order_type: str = "LIMIT",
        price: float | None = None,
        trigger_price: float | None = None,
    ) -> dict:
        if side not in ("BUY", "SELL"):
            raise MegaBullExecutionError("Order side must be BUY or SELL")
        if duration not in ("MIS", "CNC"):
            raise MegaBullExecutionError("Order duration must be MIS or CNC")
        if order_type not in ("LIMIT", "MKT", "SL"):
            raise MegaBullExecutionError("Unsupported order type")
        if not isinstance(instrument_token, str) or not re.fullmatch(r"[1-9][0-9]*", instrument_token):
            raise MegaBullExecutionError("Order requires a verified positive instrument token")
        if type(qty) is not int or qty <= 0:
            raise MegaBullExecutionError("Order quantity must be a positive integer")
        payload: dict[str, Any] = {
            "instrumentToken": instrument_token,
            "qty": qty,
            "type": side,
            "duration": duration,
            "orderType": order_type,
        }
        for field, value, required in (("price", price, order_type == "LIMIT"),
                                       ("triggerPrice", trigger_price, order_type == "SL")):
            if value is None and not required:
                continue
            if type(value) not in (float, int, Decimal) or not math.isfinite(value) or value <= 0:
                raise MegaBullExecutionError(f"Order requires a finite positive {field}")
            payload[field] = float(value)
        return payload

    def place_order(self, **order) -> dict:
        return self._call("POST", "/api/order/buysell", self._order_payload(**order))

    def modify_order(self, order_id: int, **order) -> dict:
        if type(order_id) is not int or order_id <= 0:
            raise MegaBullExecutionError("Modify requires a positive order ID")
        return self._call("PUT", f"/api/order/buysell/{order_id}", self._order_payload(**order))

    def cancel_orders(self, order_ids: list[int]) -> Any:
        if not order_ids:
            return []
        if any(type(i) is not int or i <= 0 for i in order_ids) or len(set(order_ids)) != len(order_ids):
            raise MegaBullExecutionError("Cancel requires unique positive order IDs")
        result = self._call("PUT", "/api/order/bulk/cancel", order_ids)
        if (not isinstance(result, list) or len(result) != len(order_ids)
                or any(not isinstance(r, dict) or type(r.get("id")) is not int
                       or r.get("status") != "SUCCESS" for r in result)
                or {r["id"] for r in result} != set(order_ids)):
            raise MegaBullExecutionError("Cancellation unconfirmed. Reconcile the requested orders.")
        return result


@dataclass
class TrackedPosition:
    intent_id: str
    strategy_id: str
    strategy_version: str
    option_symbol: str
    instrument_token: str
    underlying: str
    side: str
    units: int
    entry_order_id: int | None
    entry_price: Decimal
    stop_price: Decimal
    target_price: Decimal
    planned_loss_inr: Decimal
    entry_costs_inr: Decimal
    opened_at_utc: str
    regime: str
    status: str = "PENDING_ENTRY"  # PENDING_ENTRY -> OPEN -> PENDING_EXIT -> CLOSED
    exit_order_id: int | None = None
    exit_price: Decimal | None = None
    exit_reason: str | None = None
    cancel_requested: bool = False
    authorization: dict | None = None
    stage_a_sha256: str | None = None
    entry_fill_sha256: str | None = None
    exit_fill_sha256: str | None = None


def serialized(method):
    @wraps(method)
    def invoke(self, *args, **kwargs):
        with self._execution_lock:
            return method(self, *args, **kwargs)
    return invoke


class PaperExecutionManager:
    """Manages idempotent paper entries, position monitoring, exits, and MegaBull reconciliation."""

    def __init__(
        self,
        client: MegaBullClient,
        *,
        cost_schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
        on_trade_event: Callable[[dict], None] | None = None,
    ):
        self._execution_lock = RLock()
        self.last_account = {}
        self.last_reconciled_utc = None
        self.on_account_change = None
        self._last_account_digest = None
        self.last_warning = None
        self.external_reviews = {}
        self.client = client
        self.cost_schedule = cost_schedule
        self.on_trade_event = on_trade_event
        self.before_exit = None
        self.submitted_intents: dict[str, dict] = {}
        self.active_position: TrackedPosition | None = None
        self.completed_trades: list[dict] = []
        self.uncertain: bool = False
        self.daily_stop: bool = False
        self.intervention_required: bool = False
        self.intervention_reasons = set()
        self.realized_pnl_today: Decimal = Decimal("0.00")
        self.total_realized_pnl: Decimal = Decimal("0.00")
        self.completed_today: int = 0
        self.session_day: str | None = None

    def _emit_trade_event(self, payload: dict) -> None:
        if self.on_trade_event is None:
            return
        try:
            self.on_trade_event(payload)
        except Exception:
            pass

    def _roll_session_if_needed(self, at: datetime) -> None:
        day = at.astimezone(IST).date().isoformat()
        if self.session_day != day:
            if self.active_position is not None:
                # Overnight open position triggers mandatory intervention/reconciliation block.
                self.uncertain = True
                self.intervention_required = True
                self.intervention_reasons.add("overnight_position")
            self.session_day = day
            self.realized_pnl_today = Decimal("0.00")
            self.completed_today = 0
            self.daily_stop = False

    @serialized
    def reconcile(self, at: datetime | None = None, *, account_reads=None) -> dict:
        """Reconcile open orders and positions directly from MegaBull."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        orders_payload, positions_payload = (account_reads if account_reads is not None else
                                            (self.client.get_orders(), self.client.get_positions()))

        if (not isinstance(orders_payload, dict) or not isinstance(positions_payload, list)
                or any(not isinstance(orders_payload.get(key), list) for key in ("open", "executed"))):
            self.uncertain = True
            raise MegaBullExecutionError("Unrecognized reconciliation payload")
        open_orders = orders_payload["open"]
        executed_orders = orders_payload["executed"]
        for rows, statuses in ((open_orders, ("PENDING",)), (executed_orders, ("COMPLETE", "CANCELLED"))):
            if any(not isinstance(o, dict) or type(o.get("id")) is not int or o["id"] <= 0
                   or o.get("status") not in statuses for o in rows):
                self.uncertain = True
                raise MegaBullExecutionError("Invalid paper order ID or status in reconciliation.")
        open_by_id = {o["id"]: o for o in open_orders}
        exec_by_id = {o["id"]: o for o in executed_orders}
        if any(not isinstance(p, dict) or type(p.get("qty")) is not int for p in positions_payload):
            self.uncertain = True
            raise MegaBullExecutionError("Invalid broker position quantity in reconciliation.")
        long_positions = [p for p in positions_payload if p["qty"] != 0]
        if (len(open_by_id) != len(open_orders) or len(exec_by_id) != len(executed_orders)
                or open_by_id.keys() & exec_by_id.keys()):
            self.uncertain = True
            raise MegaBullExecutionError("Duplicate or missing paper order IDs")

        self.last_account = dict(checked_utc=now.isoformat(), outstanding_ids=sorted(open_by_id),
                                 positions=[{k: p.get(k) for k in ("instrumentToken", "qty", "duration")}
                                            for p in positions_payload])
        known_ids = {i for t in self.completed_trades for i in (t["entry_order_id"], t["exit_order_id"])}
        if self.active_position:
            known_ids.update((self.active_position.entry_order_id, self.active_position.exit_order_id))
        for review in self.external_reviews.values():
            known_ids.update(review["order_ids"])
        unexpected = sorted(i for i, r in exec_by_id.items() if r["status"] == "COMPLETE" and i not in known_ids)
        self.last_account["unattributed_order_ids"] = unexpected
        if self.active_position:
            self.last_account["tracked_units"] = self.active_position.units
            self.last_account["tracked_token"] = self.active_position.instrument_token
        if unexpected:
            self.uncertain = True
        raw = json.dumps({"orders": orders_payload, "positions": positions_payload}, default=str, sort_keys=True).encode()
        account_digest = digest(raw)
        if self.on_account_change and account_digest != self._last_account_digest and (executed_orders or open_orders or long_positions):
            self.on_account_change(orders_payload, positions_payload, now)
            self._last_account_digest = account_digest
        # Detect unrecognized positions or short positions (strictly prohibited!).
        for p in long_positions:
            if int(p.get("qty", 0)) < 0:
                self.uncertain = True
                self.intervention_required = True
                self.intervention_reasons.add("external_short")
                raise MegaBullExecutionError("Prohibited short position detected in paper account")

        if self.active_position is None and (long_positions or open_orders):
            self.uncertain = True
            return {
                "reconciled": False,
                "uncertain": True,
                "reason": "untracked_broker_orders_or_positions",
                "open_orders": len(open_orders),
                "open_positions": len(long_positions),
            }

        if self.active_position is not None:
            pos = self.active_position
            confirmed_long = (len(long_positions) == 1 and long_positions[0].get("instrumentToken") == pos.instrument_token
                              and long_positions[0].get("duration") == "MIS" and long_positions[0]["qty"] == pos.units)
            if unexpected and pos.status in ("OPEN", "PENDING_EXIT"):
                raise MegaBullExecutionError(f"Unattributed executions {unexpected}. Verify exposure before managing this position.")
            if pos.status == "OPEN" and (not confirmed_long or open_orders):
                self.uncertain = True
                raise MegaBullExecutionError(f"Tracked {pos.units} units of {pos.instrument_token}. "
                                             f"Broker positions {self.last_account['positions']}, outstanding {sorted(open_by_id)}.")
            if pos.status == "EXIT_UNCERTAIN":
                self.uncertain = True
                raise MegaBullExecutionError("Uncertain exit order state requires operator reconciliation")
            if pos.status in ("PENDING_ENTRY", "PENDING_EXIT"):
                tracked_id = pos.entry_order_id if pos.status == "PENDING_ENTRY" else pos.exit_order_id
                order = exec_by_id.get(tracked_id) or open_by_id.get(tracked_id)
                side = "BUY" if pos.status == "PENDING_ENTRY" else "SELL"
                if (not order or order.get("type") != side or order.get("duration") != "MIS"
                        or order.get("instrumentToken") != pos.instrument_token
                        or type(order.get("qty")) is not int or order["qty"] != pos.units
                        or open_by_id.keys() - {tracked_id}):
                    self.uncertain = True
                    raise MegaBullExecutionError("Tracked paper order disagrees with broker. Reconcile the account.")
                if order["status"] == "COMPLETE":
                    price = order.get("price")
                    if type(price) not in (int, float, Decimal) or not math.isfinite(price) or price <= 0:
                        self.uncertain = True
                        raise MegaBullExecutionError("Complete paper order lacks a finite positive fill price.")
                elif order.get("filledQty", 0) != 0:
                    self.uncertain = True
                    raise MegaBullExecutionError("Nonterminal or cancelled order reports a partial fill. Verify the broker history.")
                elif bool(long_positions) != (pos.status == "PENDING_EXIT") or (long_positions and not confirmed_long):
                    self.uncertain = True
                    raise MegaBullExecutionError("Position quantity disagrees with the pending or cancelled order.")
            if pos.status == "PENDING_ENTRY" and pos.entry_order_id is not None:
                if pos.entry_order_id in exec_by_id:
                    ord_row = exec_by_id[pos.entry_order_id]
                    if ord_row["status"] == "COMPLETE":
                        filled_qty = ord_row.get("filledQty", ord_row.get("qty", 0))
                        if unexpected or not confirmed_long or open_orders or type(filled_qty) is not int or filled_qty != pos.units:
                            self.uncertain = True
                            warning = (pos.intent_id, tracked_id, filled_qty, str(self.last_account["positions"]), tuple(open_by_id))
                            if warning != self.last_warning:
                                self.last_warning = warning
                                self._emit_trade_event({
                                    "positions": self.last_account["positions"],
                                    "outstanding_ids": sorted(open_by_id),
                                    "event_type": "PARTIAL_OR_UNCERTAIN_FILL",
                                    "intent_id": pos.intent_id,
                                    "order_id": pos.entry_order_id,
                                    "expected_qty": pos.units,
                                    "filled_qty": filled_qty if type(filled_qty) is int else None,
                                })
                        else:
                            fill_p = Decimal(str(ord_row["price"]))
                            pos.entry_price = fill_p
                            pos.entry_fill_sha256 = digest(json.dumps(ord_row, default=str, sort_keys=True).encode())
                            pos.entry_costs_inr = leg_charges(fill_p, pos.units, "BUY", schedule=self.cost_schedule)["total_charges"]
                            pos.status = "OPEN"
                            self._emit_trade_event({
                                **(pos.authorization or {}),
                                "event_type": "ENTRY_CONFIRMED",
                                "intent_id": pos.intent_id,
                                "order_id": pos.entry_order_id,
                                "strategy_id": pos.strategy_id,
                                "strategy_version": pos.strategy_version,
                                "underlying": pos.underlying,
                                "option_symbol": pos.option_symbol,
                                "side": pos.side,
                                "units": pos.units,
                                "entry_price": str(pos.entry_price),
                                "stop_price": str(pos.stop_price),
                                "target_price": str(pos.target_price),
                                "opened_at_utc": pos.opened_at_utc,
                            })
                    elif ord_row["status"] == "CANCELLED":
                        self._emit_trade_event({
                            **(pos.authorization or {}),
                            "event_type": "ORDER_REJECTED",
                            "intent_id": pos.intent_id,
                            "order_id": pos.entry_order_id,
                            "option_symbol": pos.option_symbol,
                            "broker_status": ord_row["status"],
                        })
                        self.active_position = None
            elif pos.status == "PENDING_EXIT" and pos.exit_order_id is not None:
                if pos.exit_order_id in exec_by_id:
                    ord_row = exec_by_id[pos.exit_order_id]
                    if ord_row["status"] == "COMPLETE":
                        filled_qty = ord_row.get("filledQty", ord_row["qty"])
                        if long_positions or open_orders or type(filled_qty) is not int or filled_qty != pos.units:
                            self.uncertain = True
                            raise MegaBullExecutionError("Incomplete exit fill evidence")
                        exit_p = Decimal(str(ord_row["price"]))
                        pos.exit_fill_sha256 = digest(json.dumps(ord_row, default=str, sort_keys=True).encode())
                        self._finalize_closed_position(exit_p, now)
                    elif ord_row["status"] == "CANCELLED":
                        # Exit failed; position remains open and must be re-exited or checked.
                        pos.status = "OPEN"
                        pos.exit_order_id = None

        if not self.uncertain:
            self.last_reconciled_utc = now.isoformat()
        return {
            "reason": "unattributed_broker_orders" if unexpected else "execution_uncertain" if self.uncertain else None,
            "reconciled": not self.uncertain,
            "uncertain": self.uncertain,
            "evidence_sha256": account_digest,
            "open_orders": len(open_orders),
            "open_positions": len(long_positions),
            "active_status": self.active_position.status if self.active_position else "FLAT",
        }

    def _finalize_closed_position(self, exit_price: Decimal, closed_at: datetime) -> dict:
        pos = self.active_position
        assert pos is not None
        exit_chg = leg_charges(exit_price, pos.units, "SELL", schedule=self.cost_schedule)["total_charges"]
        gross = (exit_price - pos.entry_price) * pos.units
        total_costs = pos.entry_costs_inr + exit_chg
        net = gross - total_costs

        self.realized_pnl_today += net
        self.total_realized_pnl += net
        self.completed_today += 1
        if self.realized_pnl_today <= -Decimal(APPROVED_POLICY.daily_loss_limit_inr):
            self.daily_stop = True
        if self.total_realized_pnl <= -Decimal(APPROVED_POLICY.baseline_drawdown_limit_inr):
            self.intervention_required = True
            self.intervention_reasons.add("drawdown")

        # Post-trade learning review record (Section 10.5) - never mutates active strategy parameters.
        trade_record = {
            "intent_id": pos.intent_id,
            "entry_order_id": pos.entry_order_id,
            "exit_order_id": pos.exit_order_id,
            "entry_fill_sha256": pos.entry_fill_sha256,
            "exit_fill_sha256": pos.exit_fill_sha256,
            **(pos.authorization or {}),
            "stage_a_sha256": pos.stage_a_sha256,
            "strategy_id": pos.strategy_id,
            "strategy_version": pos.strategy_version,
            "underlying": pos.underlying,
            "option_symbol": pos.option_symbol,
            "side": pos.side,
            "units": pos.units,
            "opened_at_utc": pos.opened_at_utc,
            "closed_at_utc": closed_at.isoformat(),
            "entry_price": str(pos.entry_price),
            "exit_price": str(exit_price),
            "stop_price": str(pos.stop_price),
            "target_price": str(pos.target_price),
            "exit_reason": pos.exit_reason or "reconciled_exit",
            "gross_pnl_inr": str(gross.quantize(Decimal("0.01"))),
            "costs_inr": str(total_costs.quantize(Decimal("0.01"))),
            "net_pnl_inr": str(net.quantize(Decimal("0.01"))),
            "planned_loss_inr": str(pos.planned_loss_inr),
            "regime": pos.regime,
            "post_trade_review": {
                "within_planned_risk": net >= -pos.planned_loss_inr,
                "hit_target": (pos.exit_reason == "target"),
                "regime_at_entry": pos.regime,
            },
        }
        self.completed_trades.append(trade_record)
        self.active_position = None
        self._emit_trade_event({
            "event_type": "EXIT_CONFIRMED",
            "trade": trade_record,
            "daily_realized_pnl_inr": str(self.realized_pnl_today.quantize(Decimal("0.01"))),
        })
        return trade_record

    def risk_limits(self):
        risk = self.active_position.planned_loss_inr if self.active_position else Decimal(0)
        debits = {day: Decimal(review["risk_adjustment"]) for day, review in self.external_reviews.items()}
        return remaining_limits(self.realized_pnl_today + debits.get(self.session_day, 0),
                                self.total_realized_pnl + sum(debits.values()), risk)

    @serialized
    def submit_entry(self, opportunity_record: dict, *, intent_id: str | None = None, at: datetime | None = None) -> dict:
        """Submit a paper BUY order only after verifying duplicate-prevention and policy gates."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self._roll_session_if_needed(now)

        sel = opportunity_record.get("selected_opportunity")
        if opportunity_record.get("decision") != "TRADE CANDIDATE" or not sel:
            return {"status": "SKIPPED", "reason": "no_trade_candidate"}

        stable_id = intent_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"{sel['option_symbol']}:{opportunity_record['decision_sha256']}"))
        if stable_id in self.submitted_intents:
            return {"status": "DUPLICATE_PREVENTED", "intent_id": stable_id, "prior": self.submitted_intents[stable_id]}

        if self.uncertain or self.daily_stop or self.intervention_required:
            return {"status": "BLOCKED", "reason": "risk_or_uncertainty_latch_active"}
        if self.active_position is not None:
            return {"status": "BLOCKED", "reason": "one_position_rule_active"}
        if self.completed_today >= APPROVED_POLICY.max_completed_trades_per_day:
            return {"status": "BLOCKED", "reason": "daily_trade_limit_reached"}
        if sel["side"] not in ("CE", "PE"):
            raise MegaBullExecutionError("Only long CE/PE entries permitted")

        # Derive the full costed loss again immediately before the only order write.
        try:
            size = sel["lot_size"]
            if (type(size) is not int or size <= 0 or type(sel["lots"]) is not int or sel["lots"] != 1
                    or type(sel["ask_qty"]) is not int or sel["ask_qty"] < size):
                raise ValueError
            units = size
            bid, entry_price, stop, target = (Decimal(str(sel[k])) for k in
                                              ("bid", "entry_ask", "stop_bid", "target_bid"))
            if (not 0 < bid <= entry_price or stop <= 0
                    or any(v % OPTION_TICK for v in (bid, entry_price, stop, target))):
                raise ValueError
            lot, _ = build_costed_long_lot(option_type=sel["side"], lot_size=size, entry_price=entry_price,
                                           stop_price=stop, target_price=target, bid=bid, ask=entry_price,
                                           schedule=self.cost_schedule)
            sizing = assess_long_position(lot, 1, limits=self.risk_limits())
            if (sizing["status"] != "WITHIN LOT LIMITS"
                    or Decimal(sizing["planned_loss_inr"]) != Decimal(sel["planned_loss_inr"])):
                raise ValueError
        except (ArithmeticError, KeyError, ValueError, TypeError):
            return {"status": "BLOCKED", "reason": "invalid_or_over_budget_plan"}

        # Keep the intent reserved even when the network loses the acknowledgement.
        self.submitted_intents[stable_id] = dict(status="SUBMISSION_UNCERTAIN", intent_id=stable_id)
        self.uncertain = True
        resp = self.client.place_order(
            instrument_token=sel["instrument_token"],
            qty=units,
            side="BUY",
            duration="MIS",
            order_type="LIMIT",
            price=float(entry_price),
        )
        order_id = resp.get("id") if isinstance(resp, dict) else None
        if type(order_id) is not int or order_id <= 0:
            self.uncertain = True
            raise MegaBullExecutionError("MegaBull order acknowledgement lacks a positive id")

        self.uncertain = False
        entry_chg = leg_charges(entry_price, units, "BUY", schedule=self.cost_schedule)["total_charges"]
        self.active_position = TrackedPosition(
            authorization=opportunity_record.get("authorization"),
            stage_a_sha256=(opportunity_record.get("authorization") or {}).get("stage_a_sha256"),
            intent_id=stable_id,
            strategy_id=sel["strategy_id"],
            strategy_version=sel["strategy_version"],
            option_symbol=sel["option_symbol"],
            instrument_token=sel["instrument_token"],
            underlying=sel["underlying"],
            side=sel["side"],
            units=units,
            entry_order_id=int(order_id),
            entry_price=entry_price,
            stop_price=Decimal(sel["stop_bid"]),
            target_price=Decimal(sel["target_bid"]),
            planned_loss_inr=Decimal(sel["planned_loss_inr"]),
            entry_costs_inr=entry_chg,
            opened_at_utc=now.isoformat(),
            regime=(opportunity_record.get("market_conditions") or {}).get(f"{sel['underlying'].lower()}_regime") or "unknown",
            status="PENDING_ENTRY",
        )
        receipt = {
            **(self.active_position.authorization or {}),
            "status": "SUBMITTED",
            "intent_id": stable_id,
            "order_id": int(order_id),
            "instrument_token": sel["instrument_token"],
            "units": units,
            "price": str(entry_price),
            "submitted_at_utc": now.isoformat(),
        }
        self.submitted_intents[stable_id] = receipt
        self._emit_trade_event({
            **(self.active_position.authorization or {}),
            "event_type": "ORDER_SUBMITTED",
            "intent_id": stable_id,
            "order_id": int(order_id),
            "strategy_id": sel["strategy_id"],
            "strategy_version": sel["strategy_version"],
            "underlying": sel["underlying"],
            "option_symbol": sel["option_symbol"],
            "side": sel["side"],
            "units": units,
            "price": str(entry_price),
        })
        return receipt

    @serialized
    def manage_open_position(self, current_bid: float | None, at: datetime) -> dict | None:
        """Check stop-loss, target, and mandatory EOD square-off for any active paper position."""
        if self.active_position is None:
            return None
        pos = self.active_position
        if pos.status == "EXIT_UNCERTAIN":
            return {"action": "operator_reconciliation_required"}
        if pos.status == "OPEN":
            self.reconcile(at)
        if pos.status == "PENDING_ENTRY":
            # Poll to verify whether entry filled.
            self.reconcile(at)
            if self.active_position is None or self.active_position.status != "OPEN":
                return {"action": "awaiting_entry_fill"}
            pos = self.active_position

        if pos.status == "PENDING_EXIT":
            self.reconcile(at)
            return {"action": "awaiting_exit_fill"}

        phase = market_phase(at)
        exit_reason = None
        if phase["square_off_required"]:
            exit_reason = "mandatory_intraday_square_off"
        elif current_bid is not None:
            bid_dec = Decimal(str(current_bid))
            if bid_dec <= pos.stop_price:
                exit_reason = "stop_loss"
            elif bid_dec >= pos.target_price:
                exit_reason = "target"

        if exit_reason is None:
            return {"action": "hold", "option_symbol": pos.option_symbol}

        exit_type = "MKT" if exit_reason == "mandatory_intraday_square_off" or current_bid is None else "LIMIT"
        # A timeout after transmission must never cause a second SELL.
        pos.status = "EXIT_UNCERTAIN"
        pos.exit_reason = exit_reason
        if self.before_exit:
            self.before_exit()
        resp = self.client.place_order(
            instrument_token=pos.instrument_token,
            qty=pos.units,
            side="SELL",
            duration="MIS",
            order_type=exit_type,
            price=float(current_bid) if (exit_type == "LIMIT" and current_bid is not None) else None,
        )
        exit_oid = resp.get("id") if isinstance(resp, dict) else None
        if type(exit_oid) is not int or exit_oid <= 0:
            self.uncertain = True
            raise MegaBullExecutionError("MegaBull exit order acknowledgement lacks a positive id")
        pos.status = "PENDING_EXIT"
        pos.exit_order_id = int(exit_oid)
        pos.exit_price = Decimal(str(current_bid)) if current_bid is not None else pos.entry_price
        return {
            "action": "exit_submitted",
            "reason": exit_reason,
            "order_id": int(exit_oid),
            "option_symbol": pos.option_symbol,
        }

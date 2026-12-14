"""MegaBull Paper Execution Engine, Idempotent Order Lifecycle, and Exit Manager.

Strictly isolated to api.megabull.in paper execution. Contains ZERO live brokerage endpoints.
"""

from __future__ import annotations

import csv
import io
import http.client
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from .archive import digest, json_digest
from .costs import CostSchedule, DEFAULT_COST_SCHEDULE, leg_charges
from .history import IST, _unique_keys
from .policy import APPROVED_POLICY, LongLot
from .schedule import market_phase


MEGABULL_HOST = "api.megabull.in"
LIMIT = 8 * 1024 * 1024


class MegaBullExecutionError(ValueError):
    """Sanitized MegaBull API or execution safety failure."""

    def __init__(self, message: str, *, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


def _http_request(method: str, path: str, key: str, body: dict | list | None = None) -> tuple[int, bytes]:
    payload_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
    headers = {"api-key": key, "Accept": "application/json"}
    if payload_bytes is not None:
        headers["Content-Type"] = "application/json"

    conn = http.client.HTTPSConnection(MEGABULL_HOST, timeout=15)
    try:
        conn.request(method, path, body=payload_bytes, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(LIMIT + 1)
        if len(raw) > LIMIT or key.encode("ascii") in raw:
            raise MegaBullExecutionError("MegaBull response exceeded size limit or echoed credentials")
        return resp.status, raw
    except (OSError, http.client.HTTPException) as exc:
        raise MegaBullExecutionError(f"MegaBull transport failure on {method} {path}: {type(exc).__name__}") from None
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

    def _call(self, method: str, path: str, body: dict | list | None = None) -> Any:
        status, raw = self._transport(method, path, self._key, body)
        if status < 200 or status >= 300:
            raise MegaBullExecutionError(f"MegaBull {method} {path} returned HTTP {status}", http_status=status)
        try:
            return json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError, ArithmeticError):
            raise MegaBullExecutionError(f"MegaBull {method} {path} returned invalid JSON") from None

    def instrument_tokens(self) -> dict[str, str]:
        """Resolve exact exchange trading symbols from the paper provider's own list."""
        url = self._call("GET", "/api/marketwatch/instruments").get("downloadUrl")
        host = "megabull-open.s3.us-east-1.amazonaws.com"
        path = "/Instrument-prod.csv"
        if url != f"https://{host}{path}":
            raise MegaBullExecutionError("Unrecognized MegaBull instrument source")
        # A separate public request must never carry the paper account key or follow redirects.
        conn = http.client.HTTPSConnection(host, timeout=10)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            raw = response.read(64 * 1024 * 1024 + 1)
            if response.status != 200 or len(raw) > 64 * 1024 * 1024:
                raise MegaBullExecutionError("MegaBull instrument list unavailable")
        finally:
            conn.close()
        tokens = {}
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
            symbol = row["tradingSymbol"]
            if symbol.startswith(("NIFTY", "BANKNIFTY")) and symbol.endswith(("CE", "PE")):
                token = row["instrumentToken"]
                if not token.isdigit() or symbol in tokens:
                    raise MegaBullExecutionError("Ambiguous MegaBull option mapping")
                tokens[symbol] = token
        if not tokens or len(set(tokens.values())) != len(tokens):
            raise MegaBullExecutionError("Missing or duplicate MegaBull instrument tokens")
        return {"NSE:" + symbol: token for symbol, token in tokens.items()}

    def get_user(self) -> dict:
        return self._call("GET", "/api/user/my")

    def get_orders(self) -> dict:
        return self._call("GET", "/api/order/my")

    def get_positions(self) -> list[dict]:
        return self._call("GET", "/api/position/my")

    def place_order(
        self,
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
        if order_type not in ("LIMIT", "MKT", "SL", "SL-M"):
            raise MegaBullExecutionError("Unsupported order type")
        if type(qty) is not int or qty <= 0:
            raise MegaBullExecutionError("Order quantity must be a positive integer")
        payload: dict[str, Any] = {
            "instrumentToken": instrument_token,
            "qty": qty,
            "type": side,
            "duration": duration,
            "orderType": order_type,
        }
        if price is not None:
            payload["price"] = float(price)
        if trigger_price is not None:
            payload["triggerPrice"] = float(trigger_price)
        return self._call("POST", "/api/order/buysell", payload)

    def modify_order(self, order_id: int, *, qty: int | None = None, price: float | None = None,
                     order_type: str | None = None) -> dict:
        payload: dict[str, Any] = {}
        if qty is not None:
            payload["qty"] = int(qty)
        if price is not None:
            payload["price"] = float(price)
        if order_type is not None:
            payload["orderType"] = order_type
        return self._call("PUT", f"/api/order/buysell/{int(order_id)}", payload)

    def cancel_orders(self, order_ids: list[int]) -> Any:
        if not order_ids:
            return []
        return self._call("PUT", "/api/order/bulk/cancel", [int(oid) for oid in order_ids])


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


class PaperExecutionManager:
    """Manages idempotent paper entries, position monitoring, exits, and MegaBull reconciliation."""

    def __init__(
        self,
        client: MegaBullClient,
        *,
        cost_schedule: CostSchedule = DEFAULT_COST_SCHEDULE,
        on_trade_event: Callable[[dict], None] | None = None,
    ):
        self.client = client
        self.cost_schedule = cost_schedule
        self.on_trade_event = on_trade_event
        self.submitted_intents: dict[str, dict] = {}
        self.active_position: TrackedPosition | None = None
        self.completed_trades: list[dict] = []
        self.uncertain: bool = False
        self.daily_stop: bool = False
        self.intervention_required: bool = False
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
            self.session_day = day
            self.realized_pnl_today = Decimal("0.00")
            self.completed_today = 0
            self.daily_stop = False

    def reconcile(self, at: datetime | None = None) -> dict:
        """Reconcile open orders and positions directly from MegaBull."""
        now = (at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        orders_payload = self.client.get_orders()
        positions_payload = self.client.get_positions()

        if (not isinstance(orders_payload, dict) or not isinstance(positions_payload, list)
                or any(not isinstance(orders_payload.get(key), list) for key in ("open", "executed"))):
            self.uncertain = True
            raise MegaBullExecutionError("Unrecognized reconciliation payload")
        open_orders = orders_payload["open"]
        executed_orders = orders_payload["executed"]
        open_by_id = {int(o["id"]): o for o in open_orders if "id" in o}
        exec_by_id = {int(o["id"]): o for o in executed_orders if "id" in o}
        long_positions = [p for p in positions_payload if int(p["qty"]) != 0]
        if (len(open_by_id) != len(open_orders) or len(exec_by_id) != len(executed_orders)
                or open_by_id.keys() & exec_by_id.keys()):
            self.uncertain = True
            raise MegaBullExecutionError("Duplicate or missing paper order IDs")

        # Detect unrecognized positions or short positions (strictly prohibited!).
        for p in long_positions:
            if int(p.get("qty", 0)) < 0:
                self.uncertain = True
                self.intervention_required = True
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
            if pos.status == "OPEN" and (not confirmed_long or open_orders):
                self.uncertain = True
                raise MegaBullExecutionError("Tracked position disagrees with broker")
            if pos.status == "PENDING_ENTRY" and pos.entry_order_id is not None:
                if pos.entry_order_id in exec_by_id:
                    ord_row = exec_by_id[pos.entry_order_id]
                    if ord_row["status"] == "COMPLETE":
                        filled_qty = ord_row.get("filledQty", ord_row.get("qty", 0))
                        if (not confirmed_long or open_orders or int(filled_qty) != pos.units
                                or ord_row.get("instrumentToken") != pos.instrument_token or not ord_row.get("avgPrice")):
                            self.uncertain = True
                            self._emit_trade_event({
                                "event_type": "PARTIAL_OR_UNCERTAIN_FILL",
                                "intent_id": pos.intent_id,
                                "order_id": pos.entry_order_id,
                                "expected_qty": pos.units,
                                "filled_qty": int(filled_qty),
                            })
                        else:
                            fill_p = Decimal(str(ord_row["avgPrice"]))
                            pos.entry_price = fill_p
                            pos.entry_costs_inr = leg_charges(fill_p, pos.units, "BUY", schedule=self.cost_schedule)["total_charges"]
                            pos.status = "OPEN"
                            self._emit_trade_event({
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
                    elif ord_row["status"] in ("CANCELLED", "REJECTED"):
                        self._emit_trade_event({
                            "event_type": "ORDER_REJECTED",
                            "intent_id": pos.intent_id,
                            "order_id": pos.entry_order_id,
                            "option_symbol": pos.option_symbol,
                            "broker_status": ord_row["status"],
                        })
                        self.active_position = None
                elif pos.entry_order_id not in open_by_id:
                    self.uncertain = True
            elif pos.status == "PENDING_EXIT" and pos.exit_order_id is not None:
                if pos.exit_order_id in exec_by_id:
                    ord_row = exec_by_id[pos.exit_order_id]
                    if ord_row["status"] == "COMPLETE":
                        if (long_positions or open_orders or not ord_row.get("avgPrice")
                                or ord_row.get("instrumentToken") != pos.instrument_token
                                or int(ord_row.get("filledQty", ord_row.get("qty", 0))) != pos.units):
                            self.uncertain = True
                            raise MegaBullExecutionError("Incomplete exit fill evidence")
                        exit_p = Decimal(str(ord_row["avgPrice"]))
                        self._finalize_closed_position(exit_p, now)
                    elif ord_row["status"] in ("CANCELLED", "REJECTED"):
                        # Exit failed; position remains open and must be re-exited or checked.
                        pos.status = "OPEN"
                        pos.exit_order_id = None

        evidence_raw = json.dumps({"orders": orders_payload, "positions": positions_payload}, default=str, sort_keys=True).encode()
        return {
            "reconciled": not self.uncertain,
            "uncertain": self.uncertain,
            "evidence_sha256": digest(evidence_raw),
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

        # Post-trade learning review record (Section 10.5) - never mutates active strategy parameters.
        trade_record = {
            "intent_id": pos.intent_id,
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

        units = int(sel["lots"]) * int(sel["lot_size"])
        entry_price = Decimal(sel["entry_ask"])
        if entry_price * units > APPROVED_POLICY.starting_capital_inr:
            return {"status": "BLOCKED", "reason": "capital_limit_exceeded"}

        resp = self.client.place_order(
            instrument_token=sel["instrument_token"],
            qty=units,
            side="BUY",
            duration="MIS",
            order_type="LIMIT",
            price=float(entry_price),
        )
        order_id = resp.get("orderId") or resp.get("id")
        if order_id is None:
            self.uncertain = True
            raise MegaBullExecutionError("MegaBull order acknowledgement missing orderId")

        entry_chg = leg_charges(entry_price, units, "BUY", schedule=self.cost_schedule)["total_charges"]
        self.active_position = TrackedPosition(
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
            regime=opportunity_record["market_conditions"].get(f"{sel['underlying'].lower()}_regime") or "unknown",
            status="PENDING_ENTRY",
        )
        receipt = {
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

    def manage_open_position(self, current_bid: float | None, at: datetime) -> dict | None:
        """Check stop-loss, target, and mandatory EOD square-off for any active paper position."""
        if self.active_position is None:
            return None
        pos = self.active_position
        if pos.status == "EXIT_UNCERTAIN":
            return {"action": "operator_reconciliation_required"}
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
        resp = self.client.place_order(
            instrument_token=pos.instrument_token,
            qty=pos.units,
            side="SELL",
            duration="MIS",
            order_type=exit_type,
            price=float(current_bid) if (exit_type == "LIMIT" and current_bid is not None) else None,
        )
        exit_oid = resp.get("orderId") or resp.get("id")
        if exit_oid is None:
            self.uncertain = True
            raise MegaBullExecutionError("MegaBull exit order acknowledgement missing orderId")
        pos.status = "PENDING_EXIT"
        pos.exit_order_id = int(exit_oid)
        pos.exit_reason = exit_reason
        pos.exit_price = Decimal(str(current_bid)) if current_bid is not None else pos.entry_price
        return {
            "action": "exit_submitted",
            "reason": exit_reason,
            "order_id": int(exit_oid),
            "option_symbol": pos.option_symbol,
        }

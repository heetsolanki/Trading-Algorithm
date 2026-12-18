"""Verify a flat MIS account from completed order receipts without assigning strategy performance."""

import hashlib
import json
from pathlib import Path
from collections import Counter
from datetime import datetime
from decimal import Decimal

from .costs import leg_charges
from .history import IST


def flat_session_review(orders, positions, completed_trades, tracked, session):
    if orders["open"] or any(type(p.get("qty")) is not int or p["qty"] != 0 for p in positions):
        raise ValueError("Account has outstanding orders or exposure. Inspect MegaBull before recovery.")
    rows = orders["executed"]
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate order IDs in account history")
    fills = {}
    net_units = Counter()
    gross = Decimal(0)
    fees = Decimal(0)
    if len({p.get("instrumentToken") for p in positions}) != len(positions):
        raise ValueError("Duplicate broker positions")
    for r in rows:
        if r["status"] == "CANCELLED":
            if r.get("filledQty", 0) != 0:
                raise ValueError("Cancelled order contains a contradictory fill quantity")
            continue
        qty, side, token = r["qty"], r["type"], r["instrumentToken"]
        timestamp = datetime.fromisoformat(r["modifiedTimestamp"])
        price = Decimal(str(r["price"]))
        if (r["status"] != "COMPLETE" or type(r["id"]) is not int or r["id"] <= 0
                or timestamp.utcoffset() is None or timestamp.astimezone(IST).date().isoformat() != session
                or side not in ("BUY", "SELL") or r["duration"] != "MIS" or not token
                or type(qty) is not int or qty <= 0 or type(r.get("filledQty", qty)) is not int or r.get("filledQty", qty) != qty
                or not price.is_finite() or price <= 0):
            raise ValueError("Incomplete or contradictory execution history. Obtain dated broker receipts.")
        signed = qty if side == "BUY" else -qty
        fills[r["id"]] = r
        net_units[token] += signed
        gross -= signed * price
        fees += leg_charges(price, qty, side)["total_charges"]
    if any(net_units.values()) or set(net_units) != {p.get("instrumentToken") for p in positions}:
        raise ValueError("Order history cannot explain all flat broker positions. Verify both sides of each contract.")
    if tracked:
        entry = fills.get(tracked.entry_order_id, {})
        if (tracked.status not in ("PENDING_ENTRY", "OPEN", "PENDING_EXIT") or entry.get("type") != "BUY"
                or entry.get("instrumentToken") != tracked.instrument_token or entry.get("qty") != tracked.units
                or datetime.fromisoformat(tracked.opened_at_utc).astimezone(IST).date().isoformat() != session):
            raise ValueError("Tracked entry or exit lacks a matching dated receipt. Inspect order history.")
        if tracked.status == "PENDING_EXIT":
            exit_row = fills.get(tracked.exit_order_id, {})
            if (exit_row.get("type") != "SELL" or exit_row.get("instrumentToken") != tracked.instrument_token
                    or exit_row.get("qty") != tracked.units):
                raise ValueError("Pending exit lacks a matching terminal sell receipt")
    quantities = Counter()
    observed_short = False
    for row in sorted(fills.values(), key=lambda r: (datetime.fromisoformat(r["modifiedTimestamp"]), r["id"])):
        quantities[row["instrumentToken"]] += row["qty"] if row["type"] == "BUY" else -row["qty"]
        observed_short |= quantities[row["instrumentToken"]] < 0
    known = set()
    credited = Decimal(0)
    for t in completed_trades:
        if datetime.fromisoformat(t["closed_at_utc"]).astimezone(IST).date().isoformat() != session:
            continue
        for leg, side in (("entry", "BUY"), ("exit", "SELL")):
            r = fills.get(t[leg + "_order_id"], {})
            if (r.get("type") != side or r["qty"] != t["units"] or Decimal(str(r["price"])) != Decimal(t[leg + "_price"])
                    or r.get("instrumentToken") != t["contract"]["instrument_token"]):
                raise ValueError("Session history disagrees with a recorded strategy fill")
            known.add(r["id"])
        credited += Decimal(t["net_pnl_inr"])
    # Broker booked P&L and order cash flows can differ. Use the lower value for risk.
    booked = sum(Decimal(str(p["pl"])) for p in positions)
    if not all(Decimal(str(p["pl"])).is_finite() for p in positions):
        raise ValueError("Broker booked P&L is unavailable")
    return dict(session=session, observed_short=observed_short, order_ids=sorted(fills), non_strategy_order_ids=sorted(fills.keys()-known),
                tracked_intent=tracked.intent_id if tracked else None, booked_gross=str(booked),
                order_gross=str(gross), modeled_fees=str(fees),
                risk_adjustment=str(min(Decimal(0), min(gross, booked)-fees-credited)),
                buys=sum(r["type"] == "BUY" for r in fills.values()),
                orders=rows, positions=positions)


def preserve_account(root, orders, positions, now):
    raw = json.dumps(dict(orders=orders, positions=positions, read_utc=now.isoformat()),
                     sort_keys=True, default=str).encode()
    folder = root / hashlib.sha256(raw).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "broker.json"
    if not dest.exists():
        tmp = dest.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(dest)


def archived_flat_account(root: Path, session, order_id, day_report):
    """Use an immutable order snapshot only with matching dated broker turnover and P&L."""
    for file in sorted(root.glob("*/broker.json"), reverse=True):
        data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() != file.parent.name:
            continue
        captured = json.loads(data)
        if datetime.fromisoformat(captured["read_utc"]).astimezone(IST).date().isoformat() != session:
            continue
        orders, positions = captured["orders"], captured["positions"]
        buys = Counter()
        for r in orders["executed"]:
            if r["type"] == "BUY" and r["status"] == "COMPLETE":
                buys[r["instrumentName"]] += r["qty"]
        expected = sorted((p["instrumentName"], p["duration"], buys[p["instrumentName"]], Decimal(str(p["pl"])))
                          for p in positions)
        reported = sorted((r["instrumentName"], r["duration"], r["qty"], Decimal(str(r["pl"]))) for r in day_report)
        if expected == reported and any(r["id"] == order_id for r in orders["executed"]):
            return orders, positions
    raise ValueError("Previous-day recovery needs a checksum-verified broker snapshot matching the dated P&L and turnover report.")

"""Read-only inventory of FYERS' public, point-in-time NSE equity derivatives file."""

import csv
import http.client
import io
import json
import re
import tempfile
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import build_opener

from .archive import _write, digest, publish_directory
from .history import IST, SYMBOLS, _RejectRedirect


MASTER_URL = "https://public.fyers.in/sym_details/NSE_FO.csv"
MAX_BYTES = 64 * 1024 * 1024


def inventory(raw):
    counts = {key: Counter() for key in SYMBOLS}
    expiries = {key: set() for key in SYMBOLS}
    lots = {key: set() for key in SYMBOLS}
    updates, tokens, tickers, contracts = set(), set(), set(), set()
    total = 0
    rows = csv.reader(io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline=""), strict=True)
    try:
        for total, row in enumerate(rows, 1):
            if len(row) != 21:
                raise ValueError("unrecognized column layout")
            underlying, side = row[13], row[16]
            if underlying not in SYMBOLS:
                continue
            if side == "XX" and row[2] == "11":
                continue  # Index futures are outside the options inventory.
            if row[2] != "14" or row[10:12] != ["10", "11"] or side not in {"CE", "PE"}:
                raise ValueError("unexpected instrument classification")
            ticker, token = row[9], row[0]
            if not (ticker.startswith("NSE:" + underlying) and ticker.endswith(side) and token.isdigit()):
                raise ValueError("invalid instrument identifiers")
            strike, tick = Decimal(row[15]), Decimal(row[4])
            lot = int(row[3])
            if not all(x.is_finite() and x > 0 for x in (strike, tick)) or lot < 1:
                raise ValueError("invalid contract specification")
            expiry = datetime.fromtimestamp(int(row[8]), IST).date()
            updated = date.fromisoformat(row[7])
            if expiry < updated:
                raise ValueError("expired contract at its provider update date")
            contract = underlying, expiry, strike, side
            if token in tokens or ticker in tickers or contract in contracts:
                raise ValueError("duplicate instrument")
            tokens.add(token)
            tickers.add(ticker)
            contracts.add(contract)
            counts[underlying][side] += 1
            lots[underlying].add(lot)
            expiries[underlying].add(expiry.isoformat())
            updates.add(updated.isoformat())
    except (ValueError, InvalidOperation, csv.Error, OSError, OverflowError) as exc:
        raise ValueError(f"Invalid public master at CSV record {rows.line_num}") from exc
    if not all(counts[key]["CE"] and counts[key]["PE"] for key in SYMBOLS):
        raise ValueError("Missing required underlying or option side in public master")
    return dict(source_rows=total, provider_update_dates=sorted(updates), underlyings={
        key: dict(counts=dict(counts[key]), lot_sizes=sorted(lots[key]), expiries=sorted(expiries[key]))
        for key in SYMBOLS})


def fetch_contracts(root: Path):
    try:
        with build_opener(_RejectRedirect()).open(MASTER_URL, timeout=30) as response:
            if response.status != 200:
                raise ValueError(f"Public FYERS master returned HTTP {response.status}")
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise ValueError(f"Public FYERS master returned HTTP {exc.code}") from None
    except (URLError, OSError, http.client.HTTPException):
        raise ValueError("Public FYERS master download failed") from None
    if len(raw) > MAX_BYTES:
        raise ValueError("Public FYERS master exceeds capture limit")
    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=root))
    receipt = dict(source=MASTER_URL, received_utc=datetime.now(timezone.utc).isoformat(),
                   raw_sha256=digest(raw), format_version=1)
    _write(stage / "NSE_FO.csv", raw)
    try:
        receipt.update(quality="observed", inventory=inventory(raw))
    except ValueError as exc:
        receipt.update(quality="rejected", reason=str(exc))
    manifest = json.dumps(receipt, sort_keys=True, indent=2).encode()
    capture_id = digest(manifest)
    _write(stage / "manifest.json", manifest)
    publish_directory(stage, root / capture_id, delays=(0.05, 0.1, 0.2, 0.5, 1.0))
    return dict(capture_id=capture_id, **receipt)


def session_contracts(root: Path, day, *, capture_id=None, as_of=None):
    """Reuse a verified same-day master, or capture it once before gathering evidence."""
    if as_of is not None and as_of.utcoffset() is None:
        raise ValueError("Contract verification time requires a UTC offset")
    captures = []
    for path in (() if capture_id else root.glob("*/manifest.json")):
        if not re.fullmatch(r"[a-f0-9]{64}", path.parent.name):
            continue
        try:
            receipt = json.loads(path.read_bytes())
        except PermissionError:
            # Discovery can use another readable receipt. A pinned master still must verify in full.
            continue
        if receipt.get("quality") != "observed":
            continue
        received = datetime.fromisoformat(receipt["received_utc"])
        if (received.utcoffset() is not None
                and received.astimezone(IST).date() == day and received <= (as_of or datetime.now(timezone.utc))):
            captures.append((received, path.parent.name))
    if capture_id:
        receipt = verify_contracts(root, capture_id)
    elif not captures and as_of is not None:
        raise ValueError("No verified FYERS derivative master at the observation time")
    else:
        receipt = verify_contracts(root, max(captures)[1]) if captures else fetch_contracts(root)
    received = datetime.fromisoformat(receipt["received_utc"])
    if (receipt["quality"] != "observed" or received.utcoffset() is None
            or received.astimezone(IST).date() != day or received > (as_of or datetime.now(timezone.utc))):
        raise ValueError("No verified FYERS derivative master")
    with (root / receipt["capture_id"] / "NSE_FO.csv").open(encoding="utf-8-sig", newline="") as stream:
        return {row[9]: dict(fy_token=row[0], lot_size=int(row[3]), strike=float(row[15]),
                             expiry=datetime.fromtimestamp(int(row[8]), IST).date().isoformat(),
                             master_sha256=receipt["capture_id"])
                for row in csv.reader(stream) if row[13] in SYMBOLS and row[16] in {"CE", "PE"}}


def verify_contracts(root: Path, capture_id: str):
    if not re.fullmatch(r"[0-9a-f]{64}", capture_id):
        raise ValueError("Expected a SHA-256 contract capture ID")
    folder = root / capture_id
    manifest = (folder / "manifest.json").read_bytes()
    if digest(manifest) != capture_id:
        raise ValueError("Invalid contract manifest checksum")
    receipt = json.loads(manifest)
    raw = (folder / "NSE_FO.csv").read_bytes()
    if receipt.get("source") != MASTER_URL or digest(raw) != receipt.get("raw_sha256"):
        raise ValueError("Invalid contract source or checksum")
    if receipt.get("quality") != "observed" or inventory(raw) != receipt.get("inventory"):
        raise ValueError("Contract capture failed inventory verification")
    return dict(capture_id=capture_id, **receipt)

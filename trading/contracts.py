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

from .archive import _write, digest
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
    stage.rename(root / capture_id)
    return dict(capture_id=capture_id, **receipt)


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

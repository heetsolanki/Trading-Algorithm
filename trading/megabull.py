"""Read-only paper-account evidence. No order mutation or portfolio write operations."""

import http.client
import json
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .archive import _write, digest, publish_directory
from .history import _unique_keys


HOST = "api.megabull.in"
READ_PATHS = {"orders": "/api/order/my", "positions": "/api/position/my"}
LIMIT = 8 * 1024 * 1024


def _read(route, key):
    connection = http.client.HTTPSConnection(HOST, timeout=15)
    try:
        connection.request("GET", READ_PATHS[route], headers={"api-key": key, "Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"MegaBull {route} returned HTTP {response.status}")
        length = response.length
        raw = response.read(LIMIT + 1)
        if length is not None and len(raw) != length:
            raise ValueError(f"MegaBull {route} response was incomplete or exceeded the size limit")
        if len(raw) > LIMIT or key.encode("ascii") in raw:
            raise ValueError(f"MegaBull {route} response exceeded the size limit or contained credential material")
        return raw
    except (OSError, http.client.HTTPException):
        raise ValueError(f"MegaBull {route} transport failed") from None
    finally:
        connection.close()


def _summarize(route, raw):
    try:
        payload = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
        counts = Counter()
        seen = set()
        if route == "orders":
            for bucket, allowed in (("open", ("PENDING",)), ("executed", ("COMPLETE", "CANCELLED"))):
                rows = payload[bucket]
                if not isinstance(rows, list):
                    raise ValueError
                for row in rows:
                    key, status, qty = row["id"], row["status"], row["qty"]
                    if (type(key) is not int or key <= 0 or key in seen or status not in allowed
                            or type(qty) is not int or qty <= 0 or not isinstance(row["instrumentToken"], str)
                            or not row["instrumentToken"]):
                        raise ValueError
                    seen.add(key)
                    counts[status] += 1
        else:
            if not isinstance(payload, list):
                raise ValueError
            for row in payload:
                token, duration, qty = row["instrumentToken"], row["duration"], row["qty"]
                if (not isinstance(token, str) or not token or duration not in ("MIS", "CNC")
                        or (token, duration) in seen or type(qty) is not int):
                    raise ValueError
                side = "LONG" if qty > 0 else "SHORT" if qty < 0 else "NEUTRAL"
                if row["type"] != side:
                    raise ValueError
                seen.add((token, duration))
                counts[side] += 1
    except (ValueError, TypeError, KeyError, RecursionError, ArithmeticError):
        return dict(quality="unrecognized response")
    return dict(quality="observed", rows=len(seen), counts=dict(counts))


def capture_reads(root: Path):
    key = os.environ.get("MEGABULL_API_KEY", "")
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("Set MEGABULL_API_KEY in the private paper-account shell")
    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=root))
    records = {}
    for route, path in READ_PATHS.items():
        try:
            raw = _read(route, key)
        except ValueError as exc:
            records[route] = dict(path=path, error=str(exc), received_utc=datetime.now(timezone.utc).isoformat())
            break
        received = datetime.now(timezone.utc).isoformat()
        _write(stage / (route + ".bin"), raw)
        records[route] = dict(path=path, raw_sha256=digest(raw), received_utc=received,
                              summary=_summarize(route, raw))
        if records[route]["summary"]["quality"] != "observed":
            break
    manifest = json.dumps(dict(format_version=1, host=HOST, reads=records), sort_keys=True, indent=2).encode()
    receipt = digest(manifest)
    _write(stage / "manifest.json", manifest)
    publish_directory(stage, root / receipt, delays=(0.05, 0.1, 0.2, 0.5))
    return verify_reads(root, receipt)


def verify_reads(root: Path, receipt):
    if not re.fullmatch(r"[0-9a-f]{64}", receipt):
        raise ValueError("Expected a MegaBull read receipt SHA-256")
    folder = root / receipt
    manifest = (folder / "manifest.json").read_bytes()
    if digest(manifest) != receipt:
        raise ValueError("MegaBull receipt digest mismatch")
    data = json.loads(manifest)
    reads = data["reads"]
    if data["format_version"] != 1 or data["host"] != HOST or set(reads) not in ({"orders"}, set(READ_PATHS)):
        raise ValueError("Unknown MegaBull receipt format or routes")
    for route, record in reads.items():
        if record["path"] != READ_PATHS[route]:
            raise ValueError("Unexpected MegaBull receipt path")
        if "error" not in record:
            raw = (folder / (route + ".bin")).read_bytes()
            if digest(raw) != record["raw_sha256"] or _summarize(route, raw) != record["summary"]:
                raise ValueError("MegaBull read evidence mismatch")
    valid = all(reads.get(r, {}).get("summary", {}).get("quality") == "observed" for r in READ_PATHS)
    return dict(receipt=receipt, reads=reads, both_reads_verified=valid, portfolio_reconciled=False,
                decision="NO TRADE", entries_enabled=False)

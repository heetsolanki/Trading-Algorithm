"""Publish and recheck a versioned projection of an independently verified option capture."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa

from .archive import publish_projection
from .expired_option import read_verified_probe
from .history import _unique_keys, decode_minute_rows


def option_table(receipt, raw):
    if receipt["report"]["quality"] != "observed" or receipt["report"]["greeks_at"] != "candle_close":
        raise ValueError("Option projection requires observed coverage and confirmed candle-close Greek timing")
    data = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_keys)
    rows = data["candles"]
    day = date.fromisoformat(receipt["request"]["range_from"])
    table, _ = decode_minute_rows([row[:6] for row in rows], day)
    # Parquet has millisecond timestamps. Use the on-disk unit for exact schema comparison.
    utc = pa.timestamp("ms", tz="UTC")
    table = table.set_column(0, "start_utc", table["start_utc"].cast(utc))
    closes = pa.array([row[0] + 60 for row in rows], type=pa.timestamp("s", tz="UTC"))
    table = table.append_column("available_at_utc", closes.cast(utc))
    for index, name in enumerate(data["columns"][6:], 6):
        values = [row[index] for row in rows]
        field_type = pa.int64() if name == "open_interest" else pa.decimal128(38, 16)
        # Arrow rejects values that would lose precision during decimal rescaling.
        table = table.append_column(name, pa.array(values, type=field_type))
    return table.replace_schema_metadata(dict(
        format_version="1", source=receipt["source"], source_endpoint=receipt["endpoint"],
        capture_id=receipt["capture_id"], raw_sha256=receipt["raw_sha256"],
        source_schema_version=str(data["schema_version"]), symbol=data["symbol"],
        resolution_minutes=data["resolution"], received_utc=receipt["received_utc"],
        greeks_at=data["greeks_at"], day_ist=day.isoformat()))


def project_option(root: Path, capture_id):
    receipt, raw = read_verified_probe(root, capture_id)
    expected = option_table(receipt, raw)
    verified = publish_projection(root / "projections" / "v1" / capture_id, "candles.parquet", expected)
    return dict(source="FYERS", capture_id=capture_id, raw_sha256=receipt["raw_sha256"],
                **verified, decision="NO TRADE")

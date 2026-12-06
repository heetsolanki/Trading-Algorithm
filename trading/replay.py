"""Offline as-of replay of completed, verified FYERS index price candles."""

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .archive import coverage, digest
from .history import SYMBOLS


PRICES = ("open", "high", "low", "close")
BAR_MINUTES = (1, 3, 5, 15, 30)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _prices(root, capture_id, symbol):
    folder = root / capture_id
    manifest = (folder / "manifest.json").read_bytes()
    if digest(manifest) != capture_id:
        raise ValueError("Replay manifest changed after archive verification")
    receipt = json.loads(manifest)
    data = (folder / "candles.parquet").read_bytes()
    if digest(data) != receipt["parquet_sha256"]:
        raise ValueError("Replay Parquet changed after archive verification")
    parquet = pq.ParquetFile(pa.BufferReader(data))
    metadata = parquet.schema_arrow.metadata or {}
    if (receipt.get("source") != "FYERS" or receipt.get("kind") != "historical_index_candles"
            or metadata.get(b"symbol") != symbol.encode() or metadata.get(b"source") != b"FYERS"
            or metadata.get(b"raw_sha256") != receipt["raw_sha256"].encode()):
        raise ValueError("Index replay source metadata mismatch")
    candles = parquet.read(columns=["start_utc", *PRICES])
    # The audited on-disk schema stores UTC timestamps in milliseconds.
    prices = candles.select(PRICES).append_column("start_ms", candles["start_utc"].cast(pa.int64()))
    prices = prices.append_column("symbol", pa.array([symbol] * len(prices)))
    return prices, dict(capture_id=capture_id, raw_sha256=receipt["raw_sha256"],
                        parquet_sha256=receipt["parquet_sha256"])


def replay_index_prices(root: Path, day: date, as_of: datetime, bar_minutes: int = 1, *,
                        capture_ids=None, calendar_version=None, inventory_sha256=None):
    import duckdb

    if as_of.utcoffset() is None:
        raise ValueError("Replay cutoff must include a UTC offset, for example 2026-03-09T09:16:00+05:30")
    if type(bar_minutes) is not int or bar_minutes not in BAR_MINUTES:
        raise ValueError("Unsupported index replay timeframe")
    as_of = as_of.astimezone(timezone.utc)
    cutoff_ms = (as_of - EPOCH) // timedelta(milliseconds=1)
    audit = coverage(root, requested_day=day, calendar_version=calendar_version, inventory_sha256=inventory_sha256)
    if (audit["archive_issues"] or {s["symbol"] for s in audit["sessions"]} != set(SYMBOLS.values())
            or any(s["minute_check"]["status"] != "complete" for s in audit["sessions"])):
        raise ValueError("Index replay requires complete, conflict-free captures of both indices and an intact archive")
    if capture_ids is not None and set(capture_ids) != set(SYMBOLS.values()):
        raise ValueError("Replay requires a pinned capture ID for each index")
    tables, sources = [], {}
    for session in audit["sessions"]:
        symbol = session["symbol"]
        # Equivalent duplicate captures have already been reconciled in coverage().
        capture_id = min(session["capture_ids"]) if capture_ids is None else capture_ids[symbol]
        if capture_id not in session["capture_ids"]:
            raise ValueError("Pinned index capture is absent from the verified session")
        table, sources[symbol] = _prices(root, capture_id, symbol)
        tables.append(table)
    # Complete session coverage above proves the earliest minute is the scheduled open.
    open_ms = tables[0]["start_ms"][0].as_py()
    width_ms = bar_minutes * 60000
    with duckdb.connect(":memory:", config={"autoinstall_known_extensions": "false",
                                            "autoload_known_extensions": "false"}) as db:
        db.register("index_prices", pa.concat_tables(tables))
        rows = db.execute("""
            WITH visible_minutes AS (
                SELECT *, start_ms - ((start_ms - ?) % ?) AS bucket
                FROM index_prices WHERE start_ms + 60000 <= ?
            )
            SELECT bucket, bucket + ? AS available_ms, symbol,
                   first(open ORDER BY start_ms), max(high), min(low), last(close ORDER BY start_ms)
            FROM visible_minutes
            GROUP BY bucket, symbol
            HAVING count(*) = ?
            ORDER BY available_ms, symbol
        """, [open_ms, width_ms, cutoff_ms, width_ms, bar_minutes]).fetchall()
    events = [
        dict(symbol=symbol, start_utc=(EPOCH + timedelta(milliseconds=start)).isoformat(),
             available_at_utc=(EPOCH + timedelta(milliseconds=available)).isoformat(),
             **{key: str(value) for key, value in zip(PRICES, values)})
        for start, available, symbol, *values in rows
    ]
    return dict(session=day.isoformat(), as_of_utc=as_of.isoformat(), decision="NO TRADE",
                entries_enabled=False, source="FYERS", calendar_version=audit["calendar_version"],
                captures=sources, source_resolution_minutes=1, bar_minutes=bar_minutes,
                availability="modeled candle close", event_count=len(events), events=events)

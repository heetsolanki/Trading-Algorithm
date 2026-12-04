"""Transactional PostgreSQL receipts for verified offline index replays."""

import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from .archive import digest
from .history import SYMBOLS
from .replay import replay_index_prices


MIGRATION = Path(__file__).with_name("migrations") / "001_index_catalog.sql"
INDEX_ORDER = (SYMBOLS["NIFTY"], SYMBOLS["BANKNIFTY"])


def _hash(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


@contextmanager
def database():
    name = os.environ.get("PGDATABASE", "")
    if not re.fullmatch(r"[a-zA-Z0-9_]+", name):
        raise ValueError("Set PGDATABASE to the local audit database name")
    try:
        with psycopg.connect(dbname=name, host="127.0.0.1", hostaddr="127.0.0.1",
                             connect_timeout=5, application_name="trading-index-catalog") as conn:
            yield conn
    except psycopg.Error as exc:
        # Provider diagnostics can include role names, connection parameters or SQL values.
        raise ValueError(f"Local PostgreSQL catalog operation failed (SQLSTATE {exc.sqlstate or 'unavailable'})") from None


def _schema(conn, *, install):
    sql = MIGRATION.read_text(encoding="utf-8")
    expected = [(1, digest(sql.encode()))]
    if install:
        # Serialize concurrent initial installs and multi-row catalog imports.
        conn.execute("SELECT pg_catalog.pg_advisory_xact_lock(42613, 1)")
    exists, = conn.execute("SELECT pg_catalog.to_regnamespace('trading_audit') IS NOT NULL").fetchone()
    if not exists:
        if not install:
            raise ValueError("No PostgreSQL audit catalog has been initialized")
        conn.execute("CREATE SCHEMA trading_audit")
        conn.execute("CREATE TABLE trading_audit.migration (version integer PRIMARY KEY, sha256 text NOT NULL)")
        conn.execute(sql)
        conn.execute("INSERT INTO trading_audit.migration VALUES (%s, %s)", expected[0])
    versions = conn.execute("SELECT version, sha256 FROM trading_audit.migration ORDER BY version").fetchall()
    if versions != expected:
        raise ValueError("PostgreSQL audit catalog migration version or checksum mismatch")


def _record(replay):
    params = {k: v for k, v in replay.items() if k not in ("events", "event_count", "captures")}
    params["replay_format_version"] = 1
    ids = tuple(replay["captures"][s]["capture_id"] for s in INDEX_ORDER)
    replay_id = _hash(dict(parameters=params, captures=replay["captures"]))
    return replay_id, params, ids, replay["event_count"], _hash(replay["events"])


def _read(conn, replay_id):
    row = conn.execute("""SELECT parameters, nifty_capture, banknifty_capture, event_count, events_sha256
                          FROM trading_audit.index_replay WHERE replay_id = %s""", (replay_id,)).fetchone()
    if row is None:
        raise ValueError("Replay ID is absent from the PostgreSQL audit catalog")
    return row


def _reconcile(conn, replay, *, insert):
    replay_id, params, ids, count, events_hash = _record(replay)
    for symbol, capture in replay["captures"].items():
        values = (replay["source"], symbol, date.fromisoformat(replay["session"]),
                  capture["raw_sha256"], capture["parquet_sha256"])
        if insert:
            conn.execute("""INSERT INTO trading_audit.index_capture
                            (capture_id, provider, symbol, session_date, raw_sha256, parquet_sha256)
                            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (capture_id) DO NOTHING""",
                         (capture["capture_id"], *values))
        stored = conn.execute("""SELECT provider, symbol, session_date, raw_sha256, parquet_sha256
                                 FROM trading_audit.index_capture WHERE capture_id = %s""",
                              (capture["capture_id"],)).fetchone()
        if stored != values:
            raise ValueError("Catalog capture disagrees with verified archive evidence")
    if insert:
        conn.execute("""INSERT INTO trading_audit.index_replay
                        (replay_id, parameters, nifty_capture, banknifty_capture, event_count, events_sha256)
                        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (replay_id) DO NOTHING""",
                     (replay_id, Jsonb(params), *ids, count, events_hash))
    if _read(conn, replay_id) != (params, *ids, count, events_hash):
        raise ValueError("Catalog replay disagrees with verified inputs or ordered events")
    return dict(replay_id=replay_id, event_count=count, events_sha256=events_hash,
                captures=replay["captures"], decision=replay["decision"], entries_enabled=False)


def catalog_replay(root, day, cutoff, bar_minutes):
    replay = replay_index_prices(root, day, cutoff, bar_minutes)
    with database() as conn:
        _schema(conn, install=True)
        return _reconcile(conn, replay, insert=True)


def verify_catalog_replay(root, replay_id):
    if not re.fullmatch(r"[0-9a-f]{64}", replay_id):
        raise ValueError("Expected a SHA-256 replay ID")
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _schema(conn, install=False)
        params, nifty, bank, _, _ = _read(conn, replay_id)
        try:
            day = date.fromisoformat(params["session"])
            cutoff = datetime.fromisoformat(params["as_of_utc"])
            bar_minutes = params["bar_minutes"]
        except (KeyError, ValueError, TypeError):
            raise ValueError("Invalid replay parameters in audit catalog") from None
        replay = replay_index_prices(root, day, cutoff, bar_minutes,
                                     capture_ids=dict(zip(INDEX_ORDER, (nifty, bank))))
        if _record(replay)[0] != replay_id:
            raise ValueError("Catalog replay ID disagrees with verified inputs")
        return _reconcile(conn, replay, insert=False)

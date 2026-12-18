"""Full system backup, integrity verification, restore, and disk-space monitoring."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .archive import digest, publish_directory


ARCHIVE_DIRS = ("history", "contracts", "expired-options", "listings", "live", "qualification_history", "incident_evidence")
_BACKUP_RENAME_DELAYS = (0.1, 0.2, 0.4, 0.8, 1.0, 1.5, 2.0, 2.0, 2.0)
_TABLE_RESTORE_ORDER = (
    "index_capture",
    "index_replay",
    "offline_decision",
    "portfolio_snapshot",
    "portfolio_check",
    "portfolio_control",
    "strategy_experiment",
    "qualification_assessment",
    "holdout_plan",
    "holdout_candidate",
    "experiment_attempt",
    "strategy_registry",
    "decision_audit",
    "paper_entry_intent",
    "paper_order_journal",
    "paper_trade_ledger",
    "runtime_control",
    "daily_report",
    "closing_assessment",
)
_SINGLETON_TABLES = {"portfolio_control", "runtime_control"}


def disk_health(root: Path = Path("var"), *, min_free_gb: float = 2.0) -> dict:
    target = root if root.exists() else Path(".")
    usage = shutil.disk_usage(target)
    free_gb = usage.free / (1024 ** 3)
    return {
        "path": str(target.resolve()),
        "total_bytes": usage.total,
        "free_bytes": usage.free,
        "free_gb": round(free_gb, 3),
        "healthy": free_gb >= min_free_gb,
        "min_free_gb": min_free_gb,
    }


def _export_postgres_tables(conn) -> dict:
    exists, = conn.execute("SELECT pg_catalog.to_regnamespace('trading_audit') IS NOT NULL").fetchone()
    if not exists:
        return {"schema_present": False, "tables": {}}

    rows = conn.execute(
        """SELECT tablename FROM pg_tables WHERE schemaname='trading_audit' ORDER BY tablename"""
    ).fetchall()
    tables: dict[str, list] = {}
    for (tbl,) in rows:
        cur = conn.execute(f"SELECT * FROM trading_audit.{tbl}")
        cols = [d.name for d in cur.description]
        recs = []
        for row in cur.fetchall():
            rec = {}
            for c, val in zip(cols, row):
                if isinstance(val, datetime):
                    rec[c] = val.isoformat()
                elif val is not None and type(val).__name__ in ("date", "UUID", "Decimal"):
                    rec[c] = str(val)
                else:
                    rec[c] = val
            recs.append(rec)
        tables[tbl] = recs
    return {"schema_present": True, "tables": tables}


def backup_full_system(
    var_root: Path,
    destination: Path,
    *,
    db_conn_factory=None,
) -> dict:
    """Create an atomic, SHA-256-verified backup of market archives and PostgreSQL audit state."""
    if destination.exists():
        raise ValueError("Choose a new backup destination directory")
    destination.parent.mkdir(parents=True, exist_ok=True)

    file_hashes: dict[str, str] = {}
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".backup-") as tmp:
        stage = Path(tmp) / "bundle"
        stage.mkdir(mode=0o700)
        arch_dest = stage / "archives"
        arch_dest.mkdir()

        for sub in ARCHIVE_DIRS:
            src = var_root / sub
            if not src.exists():
                continue
            for item in sorted(src.rglob("*")):
                if item.is_symlink() or item.is_dir():
                    continue
                rel = f"{sub}/{item.relative_to(src).as_posix()}"
                if ".pending-" in rel or ".capturing-" in rel or item.suffix == ".pending":
                    continue
                target = arch_dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                data = item.read_bytes()
                target.write_bytes(data)
                file_hashes[rel] = digest(data)

        # Risk latches, pending audit writes and receipt progress are local checkpoints.
        # A database dump alone cannot reconstruct them after a restore.
        for item in [var_root / "runtime_state.json", *var_root.glob("daily_report_*.json"),
                     *var_root.glob("closing_assessment_*.json")]:
            if item.is_file() and not item.is_symlink():
                data = item.read_bytes()
                (arch_dest / item.name).write_bytes(data)
                file_hashes[item.name] = digest(data)

        db_dump = {"schema_present": False, "tables": {}}
        if db_conn_factory is not None:
            with db_conn_factory() as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                db_dump = _export_postgres_tables(conn)
        db_bytes = json.dumps(db_dump, sort_keys=True, indent=2).encode("utf-8")
        (stage / "postgres_audit.json").write_bytes(db_bytes)

        manifest = {
            "format_version": 1,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "archive_files": file_hashes,
            "postgres_sha256": digest(db_bytes),
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True, indent=2).encode("utf-8")
        (stage / "backup_manifest.json").write_bytes(manifest_bytes)
        manifest_sha = digest(manifest_bytes)
        publish_directory(stage, destination, delays=_BACKUP_RENAME_DELAYS)

    return {
        "backup_path": str(destination),
        "backup_sha256": manifest_sha,
        "file_count": len(file_hashes),
        "postgres_included": db_dump["schema_present"],
        "postgres_tables": sorted(db_dump["tables"]),
    }


def _restore_postgres_tables(conn, db_dump: dict) -> dict:
    if not db_dump.get("schema_present"):
        return {"postgres_restored": False, "restored_tables": [], "restored_rows": 0}
    from psycopg.types.json import Jsonb
    from .catalog import _schema

    tables = db_dump.get("tables") or {}
    mig_rows = tables.get("migration") or []
    target_ver = max((int(r["version"]) for r in mig_rows), default=8)
    _schema(
        conn,
        install=True,
        decisions=target_ver >= 2,
        portfolio=target_ver >= 3,
        experiments=target_ver >= 4,
        qualifications=target_ver >= 5,
        holdouts=target_ver >= 6,
        attempts=target_ver >= 7,
        autonomous=target_ver >= 8,
    )
    installed = conn.execute("SELECT version, sha256 FROM trading_audit.migration ORDER BY version").fetchall()
    expected_mig = [(int(r["version"]), r["sha256"]) for r in sorted(mig_rows, key=lambda x: int(x["version"]))]
    if expected_mig and installed[:len(expected_mig)] != expected_mig:
        raise ValueError("Backup PostgreSQL migration versions or checksums disagree with target schema")

    col_rows = conn.execute(
        """SELECT table_name, column_name, data_type, udt_schema, udt_name, is_identity
           FROM information_schema.columns
           WHERE table_schema = 'trading_audit'"""
    ).fetchall()
    col_meta: dict[tuple[str, str], tuple[str, str, str, str]] = {
        (tbl, col): (dtype, uschema, uname, is_ident)
        for tbl, col, dtype, uschema, uname, is_ident in col_rows
    }

    ordered = [t for t in _TABLE_RESTORE_ORDER if t in tables]
    ordered.extend(sorted(t for t in tables if t != "migration" and t not in _TABLE_RESTORE_ORDER))
    restored_tables: list[str] = []
    restored_rows = 0

    for tbl in ordered:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", tbl):
            raise ValueError(f"Invalid backup table name: {tbl}")
        recs = tables.get(tbl) or []
        if not recs:
            restored_tables.append(tbl)
            continue
        cols = list(recs[0].keys())
        if any(not re.fullmatch(r"[a-z_][a-z0-9_]*", c) or (tbl, c) not in col_meta for c in cols):
            raise ValueError(f"Invalid backup column schema for table trading_audit.{tbl}")

        has_identity = any(col_meta[(tbl, c)][3] == "YES" for c in cols)
        overriding = " OVERRIDING SYSTEM VALUE" if has_identity else ""
        placeholders: list[str] = []
        for c in cols:
            dtype, uschema, uname, _ = col_meta[(tbl, c)]
            if dtype == "USER-DEFINED":
                placeholders.append(f"%s::{uschema}.{uname}")
            elif dtype in ("timestamp with time zone", "date", "uuid", "numeric"):
                placeholders.append(f"%s::{dtype}")
            else:
                placeholders.append("%s")

        if tbl in _SINGLETON_TABLES:
            updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != "singleton")
            conflict = f" ON CONFLICT (singleton) DO UPDATE SET {updates}" if updates else " ON CONFLICT DO NOTHING"
        else:
            conflict = " ON CONFLICT DO NOTHING"

        sql = (
            f"INSERT INTO trading_audit.{tbl} ({', '.join(cols)}){overriding} "
            f"VALUES ({', '.join(placeholders)}){conflict}"
        )
        for rec in recs:
            params = []
            for c in cols:
                val = rec.get(c)
                dtype = col_meta[(tbl, c)][0]
                if dtype == "jsonb" and val is not None:
                    params.append(Jsonb(val))
                else:
                    params.append(val)
            conn.execute(sql, tuple(params))

        for c in cols:
            seq_row = conn.execute(
                "SELECT pg_get_serial_sequence(%s, %s)",
                (f"trading_audit.{tbl}", c),
            ).fetchone()
            if seq_row and seq_row[0]:
                conn.execute(
                    f"SELECT setval(%s, COALESCE((SELECT MAX({c}) FROM trading_audit.{tbl}), 1), "
                    f"(SELECT COUNT(*) > 0 FROM trading_audit.{tbl}))",
                    (seq_row[0],),
                )

        db_count, = conn.execute(f"SELECT COUNT(*) FROM trading_audit.{tbl}").fetchone()
        if db_count < len(recs):
            raise ValueError(f"PostgreSQL restore verification failed for trading_audit.{tbl}")
        restored_tables.append(tbl)
        restored_rows += len(recs)

    return {"postgres_restored": True, "restored_tables": restored_tables, "restored_rows": restored_rows}


def verify_and_restore_backup(
    backup_dir: Path,
    expected_sha256: str,
    restore_var_root: Path,
    *,
    db_conn_factory=None,
) -> dict:
    """Verify every SHA-256 in a full-system backup and restore archives (and optional PostgreSQL)."""
    manifest_path = backup_dir / "backup_manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Backup manifest missing")
    manifest_bytes = manifest_path.read_bytes()
    if digest(manifest_bytes) != expected_sha256:
        raise ValueError("Backup manifest SHA-256 mismatch")

    manifest = json.loads(manifest_bytes)
    db_bytes = (backup_dir / "postgres_audit.json").read_bytes()
    if digest(db_bytes) != manifest["postgres_sha256"]:
        raise ValueError("PostgreSQL backup checksum mismatch")
    db_dump = json.loads(db_bytes)

    arch_src = backup_dir / "archives"
    for rel, expected_hash in manifest["archive_files"].items():
        fpath = arch_src / rel
        dst = restore_var_root / rel
        if (not fpath.resolve().is_relative_to(arch_src.resolve())
                or not dst.resolve().is_relative_to(restore_var_root.resolve())):
            raise ValueError("Backup archive path outside restore root")
        if dst.exists() and (not dst.is_file() or digest(dst.read_bytes()) != expected_hash):
            raise ValueError("Choose an empty restore directory. Existing data differs from backup.")
        if not fpath.is_file() or digest(fpath.read_bytes()) != expected_hash:
            raise ValueError(f"Backup archive checksum mismatch for {rel}")

    restore_var_root.mkdir(parents=True, exist_ok=True)
    for rel in manifest["archive_files"]:
        dst = restore_var_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            with dst.open("xb") as stream:
                stream.write((arch_src / rel).read_bytes())

    db_res = {"postgres_restored": False, "restored_tables": [], "restored_rows": 0}
    if db_conn_factory is not None:
        with db_conn_factory() as conn:
            db_res = _restore_postgres_tables(conn, db_dump)

    return {
        "verified": True,
        "backup_sha256": expected_sha256,
        "restored_root": str(restore_var_root),
        "restored_files": len(manifest["archive_files"]),
        "postgres_sha256": manifest["postgres_sha256"],
        **db_res,
    }

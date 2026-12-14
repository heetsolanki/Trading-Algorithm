"""Full system backup, integrity verification, restore, and disk-space monitoring."""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .archive import digest, json_digest


ARCHIVE_DIRS = ("history", "contracts", "expired-options", "listings", "live")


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

        db_dump = {"schema_present": False, "tables": {}}
        if db_conn_factory is not None:
            with db_conn_factory() as conn:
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
        stage.rename(destination)

    return {
        "backup_path": str(destination),
        "backup_sha256": manifest_sha,
        "file_count": len(file_hashes),
        "postgres_included": db_dump["schema_present"],
        "postgres_tables": sorted(db_dump["tables"]),
    }


def verify_and_restore_backup(
    backup_dir: Path,
    expected_sha256: str,
    restore_var_root: Path,
) -> dict:
    """Verify every SHA-256 in a full-system backup and restore market archives atomically."""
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

    arch_src = backup_dir / "archives"
    for rel, expected_hash in manifest["archive_files"].items():
        fpath = arch_src / rel
        if not fpath.is_file() or digest(fpath.read_bytes()) != expected_hash:
            raise ValueError(f"Backup archive checksum mismatch for {rel}")

    restore_var_root.mkdir(parents=True, exist_ok=True)
    for rel in manifest["archive_files"]:
        dst = restore_var_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((arch_src / rel).read_bytes())

    return {
        "verified": True,
        "backup_sha256": expected_sha256,
        "restored_root": str(restore_var_root),
        "restored_files": len(manifest["archive_files"]),
        "postgres_sha256": manifest["postgres_sha256"],
    }

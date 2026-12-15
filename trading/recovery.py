"""Scoped logical backups of one cataloged index replay and its original evidence."""

import json
import re
import tempfile
from pathlib import Path

from . import catalog
from .archive import digest, _write, publish_directory


FILES = ("manifest.json", "request.json", "response.bin", "candles.parquet")


def _inventory(folder, names):
    if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
        raise ValueError("Expected an ordinary evidence directory")
    if {p.name for p in folder.iterdir()} != set(names):
        raise ValueError("Recovery evidence inventory mismatch")


def _bytes(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected an ordinary evidence file")
    return path.read_bytes()


def _capture_ids(record):
    captures = record["receipt"]["captures"]
    if set(captures) != set(catalog.INDEX_ORDER):
        raise ValueError("Backup requires both index captures")
    ids = {symbol: cap["capture_id"] for symbol, cap in captures.items()}
    if len(set(ids.values())) != 2 or not all(re.fullmatch("[0-9a-f]{64}", value) for value in ids.values()):
        raise ValueError("Invalid backup capture IDs")
    return ids


def _evidence(root, record, *, copy_to=None, exact=True):
    ids = _capture_ids(record)
    if exact:
        _inventory(root, ids.values())
    if copy_to is not None:
        copy_to.mkdir(mode=0o700)
    for symbol, capture_id in ids.items():
        folder = root / capture_id
        _inventory(folder, FILES)
        manifest = _bytes(folder / "manifest.json")
        if digest(manifest) != capture_id:
            raise ValueError("Recovery manifest checksum mismatch")
        cap = record["receipt"]["captures"][symbol]
        hashes = (capture_id, json.loads(manifest)["request_sha256"], cap["raw_sha256"], cap["parquet_sha256"])
        if copy_to is not None:
            (copy_to / capture_id).mkdir()
        for name, expected in zip(FILES, hashes):
            data = manifest if name == "manifest.json" else _bytes(folder / name)
            if digest(data) != expected:
                raise ValueError(f"Recovery checksum mismatch for {name}")
            if copy_to is not None:
                _write(copy_to / capture_id / name, data)


def backup_replay(root, replay_id, destination):
    if destination.exists() or destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("Choose a new backup directory outside the source archive")
    record = catalog.verified_catalog_record(root, replay_id)
    metadata = json.dumps(dict(format_version=1, catalog=record), sort_keys=True, indent=2).encode()
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / "backup"
        stage.mkdir(mode=0o700)
        _evidence(root, record, copy_to=stage / "history", exact=False)
        _write(stage / "backup.json", metadata)
        publish_directory(stage, destination, delays=(0.05, 0.1, 0.2, 0.5, 1.0))
    return dict(backup=str(destination), backup_sha256=digest(metadata), **record["receipt"])


def restore_replay(backup, expected_hash, destination):
    if (destination.resolve().is_relative_to(backup.resolve())
            or backup.resolve().is_relative_to(destination.resolve())):
        raise ValueError("Choose separate backup and restored archive directories")
    _inventory(backup, ("backup.json", "history"))
    metadata = _bytes(backup / "backup.json")
    if digest(metadata) != expected_hash:
        raise ValueError("Backup inventory SHA-256 disagrees with the supplied digest")
    data = json.loads(metadata)
    if data.get("format_version") != 1:
        raise ValueError("Unsupported replay backup version")
    record = data["catalog"]
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / "history"
        _evidence(backup / "history", record, copy_to=stage)
        # A retry after an interrupted commit may find a fully published archive.
        existing = destination.exists()
        if existing:
            _evidence(destination, record)
        replay = catalog.pinned_replay(destination if existing else stage, record["parameters"], _capture_ids(record))
        replay_id, params, _, count, event_hash = catalog._record(replay)
        receipt = record["receipt"]
        if ((replay_id, params, count, event_hash) !=
                (receipt["replay_id"], record["parameters"], receipt["event_count"], receipt["events_sha256"])):
            raise ValueError("Restored evidence disagrees with the exported catalog record")
        with catalog.database() as db:
            new_schema = catalog._schema(db, install=True)
            # An existing catalog is only read back. A fresh schema is populated atomically.
            restored = catalog._reconcile(db, replay, insert=new_schema)
            if restored != receipt:
                raise ValueError("Restored PostgreSQL receipt disagrees with the backup")
            if not existing:
                publish_directory(stage, destination, delays=(0.05, 0.1, 0.2, 0.5, 1.0))
    return dict(archive=str(destination), backup_sha256=expected_hash,
                **catalog.verify_catalog_replay(destination, replay_id))

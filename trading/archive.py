"""Append-only FYERS captures. A directory rename publishes each finished capture."""

import hashlib
import json
import os
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from .calendar import assess_minutes, describe, load_calendar
from .history import CANDLE_SCHEMA, SYMBOLS, HistoryError, HistoryRequest, decode_history


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def _parquet_metadata(meta):
    return dict(source=meta["source"], symbol=meta["request"]["symbol"], resolution_minutes="1",
                kind=meta["kind"], raw_sha256=meta["raw_sha256"], received_utc=meta["received_utc"],
                quality=meta["quality"])


def _write(path: Path, data: bytes):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def publish_projection(folder: Path, filename: str, expected: pa.Table):
    parent = folder.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not folder.exists():
        with tempfile.TemporaryDirectory(dir=parent, prefix=".pending-") as temp:
            stage = Path(temp) / "capture"
            stage.mkdir()
            sink = pa.BufferOutputStream()
            pq.write_table(expected, sink)
            contents = sink.getvalue().to_pybytes()
            _write(stage / filename, contents)
            _write(stage / "sha256.txt", digest(contents).encode("ascii"))
            try:
                publish_directory(stage, folder, delays=())
            except OSError:
                if not folder.is_dir():
                    raise
                # A concurrent invocation may have published first. Verify its files below.
    path = folder / filename
    contents = path.read_bytes()
    parquet_hash = digest(contents)
    if (folder / "sha256.txt").read_bytes() != parquet_hash.encode("ascii"):
        raise ValueError("Parquet checksum mismatch")
    stored = pq.ParquetFile(pa.BufferReader(contents)).read()
    if not stored.equals(expected, check_metadata=True):
        raise ValueError("Parquet values, schema or provenance disagree with the raw capture")
    return dict(parquet_sha256=parquet_hash, path=str(path), rows=stored.num_rows, raw_parquet_match=True)


def publish_directory(stage: Path, destination: Path, *, delays=(0.05, 0.1, 0.2)) -> None:
    """Publish an atomic staged directory, retrying transient Windows AV/indexer handle locks."""
    for delay in delays:
        try:
            stage.rename(destination)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    stage.rename(destination)


def _publish_index_capture(stage, destination):
    # Windows can briefly deny a directory rename after all capture files have closed.
    publish_directory(stage, destination, delays=(0.05, 0.1, 0.2))


def save_capture(root: Path, query: HistoryRequest, body: bytes) -> dict:
    received = datetime.now(timezone.utc).isoformat()
    root.mkdir(parents=True, exist_ok=True)
    # Failed writes remain visible for inspection. Coverage ignores their contents.
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=root))
    raw_hash = digest(body)
    meta = dict(format_version=1, receipt_id=uuid4().hex, source="FYERS", kind="historical_index_candles",
                underlying=query.underlying, request=query.parameters(),
                received_utc=received, raw_sha256=raw_hash)
    request_bytes = json.dumps(meta, sort_keys=True).encode()
    _write(stage / "request.json", request_bytes)
    meta["request_sha256"] = digest(request_bytes)
    _write(stage / "response.bin", body)
    try:
        table, gaps = decode_history(body, query)
    except HistoryError as error:
        meta.update(quality="rejected", reason=str(error), rows=0)
    else:
        if not table.num_rows:
            meta.update(quality="empty", rows=0)
        else:
            starts = table["start_utc"]
            meta.update(quality="gaps" if gaps else "observed", rows=table.num_rows,
                        gaps_epoch=gaps,
                        first_utc=datetime.fromtimestamp(starts[0].value, timezone.utc).isoformat(),
                        last_utc=datetime.fromtimestamp(starts[-1].value, timezone.utc).isoformat())
            # Embed the provenance in the portable file as well as its receipt.
            path = stage / "candles.parquet"
            with path.open("xb") as stream:
                pq.write_table(table.replace_schema_metadata(_parquet_metadata(meta)), stream)
                stream.flush()
                os.fsync(stream.fileno())
            meta["parquet_sha256"] = digest(path.read_bytes())
            # Hash the normalized observations independently of receipt time/JSON formatting.
            meta["observations_sha256"] = digest(table.combine_chunks().to_batches()[0].serialize().to_pybytes())
    manifest = json.dumps(meta, sort_keys=True, indent=2).encode()
    version = digest(manifest)
    _write(stage / "manifest.json", manifest)
    _publish_index_capture(stage, root / version)
    return {"capture_id": version, **meta}


def _read_capture(path):
    if path.is_symlink() or path.is_junction() or any(
            (path / name).is_symlink() for name in ("manifest.json", "request.json", "response.bin", "candles.parquet")):
        raise ValueError("linked capture evidence")
    manifest = (path / "manifest.json").read_bytes()
    if digest(manifest) != path.name:
        raise ValueError("manifest checksum")
    meta = json.loads(manifest)
    if meta["format_version"] != 1:
        raise ValueError("unsupported archive version")
    request = (path / "request.json").read_bytes()
    if digest(request) != meta["request_sha256"]:
        raise ValueError("request checksum")
    keys = ("format_version", "receipt_id", "source", "kind", "underlying", "request", "received_utc", "raw_sha256")
    if (meta["source"] != "FYERS" or meta["kind"] != "historical_index_candles"
            or json.loads(request) != {key: meta[key] for key in keys}):
        raise ValueError("request provenance disagrees with index receipt")
    raw_path = path / "response.bin"
    raw = raw_path.read_bytes()
    if digest(raw) != meta["raw_sha256"]:
        raise ValueError("response checksum")
    day = date.fromisoformat(meta["request"]["range_from"])
    query = HistoryRequest(meta["underlying"], day)
    if meta["request"] != query.parameters():
        raise ValueError("request parameters disagree")
    try:
        original, gaps = decode_history(raw, query)
        quality = "gaps" if gaps else "observed"
        if not original.num_rows:
            quality = "empty"
    except HistoryError:
        quality = "rejected"
        original, gaps = None, []
    rows = original.num_rows if original is not None else 0
    if meta["quality"] != quality or meta["rows"] != rows or meta.get("gaps_epoch", []) != gaps:
        raise ValueError("raw response disagrees with receipt")
    parquet = path / "candles.parquet"
    starts = []
    if rows:
        contents = parquet.read_bytes()
        if digest(contents) != meta["parquet_sha256"]:
            raise ValueError("Parquet checksum")
        # Parquet stores second-resolution timestamps at millisecond resolution.
        # Safe cast rejects sub-second data. Compare every field to the source.
        stored = pq.ParquetFile(pa.BufferReader(contents)).read()
        expected = CANDLE_SCHEMA.set(0, pa.field("start_utc", pa.timestamp("ms", tz="UTC")))
        if not stored.schema.equals(expected):
            raise ValueError("Parquet schema disagrees with archive format")
        attrs = stored.schema.metadata or {}
        if any(not isinstance(v, str) or attrs.get(k.encode()) != v.encode()
               for k, v in _parquet_metadata(meta).items()):
            raise ValueError("Parquet provenance disagrees with index receipt")
        if not stored.cast(CANDLE_SCHEMA, safe=True).equals(original):
            raise ValueError("Parquet rows disagree with raw response")
        expected_hash = digest(original.to_batches()[0].serialize().to_pybytes())
        if meta["observations_sha256"] != expected_hash:
            raise ValueError("observation hash disagrees with raw response")
        starts = original["start_utc"].cast(pa.int64()).to_pylist()
        for label, epoch in (("first_utc", starts[0]), ("last_utc", starts[-1])):
            if meta[label] != datetime.fromtimestamp(epoch, timezone.utc).isoformat():
                raise ValueError("receipt time bounds disagree with raw response")
    elif parquet.exists() or "parquet_sha256" in meta:
        raise ValueError("unexpected Parquet file")
    return meta, starts


def scan_index_captures(root, calendar, requested_day=None, *, inventory_sha256=None):
    groups = defaultdict(list)
    issues = []
    paths = sorted(root.iterdir(), key=lambda p: p.name) if root.exists() else []
    if inventory_sha256 is not None and json_digest([path.name for path in paths]) != inventory_sha256:
        raise ValueError("Index archive inventory differs from the registered development snapshot")
    for path in paths:
        if path.name.startswith(".pending-"):
            issues.append({"capture": path.name, "issue": "incomplete capture"})
            continue
        try:
            meta, starts = _read_capture(path)
            day = date.fromisoformat(meta["request"]["range_from"])
            if requested_day is None or requested_day == day:
                meta["minute_check"] = assess_minutes(calendar.get(day), starts)
                groups[(meta["request"]["symbol"], day)].append((path.name, meta))
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            issues.append({"capture": path.name, "issue": "unreadable or corrupt capture"})
    return groups, issues


def coverage(root: Path, *, requested_day: date | None = None, calendar_version=None, inventory_sha256=None) -> dict:
    version, calendar = load_calendar(requested_day=requested_day, version=calendar_version)
    groups, issues = scan_index_captures(root, calendar, requested_day, inventory_sha256=inventory_sha256)
    if requested_day is not None:
        for symbol in SYMBOLS.values():
            groups.setdefault((symbol, requested_day), [])
    sessions = []
    for (symbol, day), captures in sorted(groups.items()):
        observed = [m for _, m in captures if m["rows"]]
        versions = {m["observations_sha256"] for m in observed}
        qualities = {m["quality"] for _, m in captures}
        if not captures:
            quality = "no capture"
        elif len(versions) > 1 or (observed and "empty" in qualities):
            quality = "conflict"
        elif "rejected" in qualities:
            quality = "review required"
        elif observed:
            quality = observed[0]["quality"]
        else:
            quality = "empty"
        item = dict(symbol=symbol, day_ist=day.isoformat(), quality=quality,
                    calendar=describe(day, version, calendar),
                    capture_ids=[key for key, _ in captures])
        if quality in ("observed", "gaps", "empty"):
            item["minute_check"] = captures[0][1]["minute_check"]
            item["raw_parquet_match"] = bool(observed)
        else:
            item["minute_check"] = {"status": "unverified"}
        if quality in ("observed", "gaps"):
            sample = observed[0]
            for name in ("rows", "first_utc", "last_utc", "gaps_epoch"):
                item[name] = sample[name]
        sessions.append(item)
    return dict(sessions=sessions, archive_issues=issues, calendar_version=version)

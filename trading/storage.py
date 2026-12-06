"""Read-only measurement of configured market evidence archives."""

import json
import os
import re
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path

from .history import SYMBOLS


def _linked(info):
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _required_files(kind, folder, files):
    """Structural check for the project's published capture and projection layouts."""
    if not re.fullmatch(r"[0-9a-f]{64}", folder.name):
        return set()
    parent = folder.parent.name
    if kind == "index_history":
        required = {"manifest.json", "request.json", "response.bin"}
        if "candles.parquet" not in files and "manifest.json" in files:
            # Empty and rejected index receipts legitimately omit Parquet.
            rows = json.loads((folder / "manifest.json").read_bytes())["rows"]
            if type(rows) is not int or rows < 0:
                raise ValueError("invalid receipt row count")
            if rows:
                required.add("candles.parquet")
        return required
    if kind == "contracts":
        return {"manifest.json", "NSE_FO.csv"}
    if kind == "expired_options":
        if parent in ("listed", "daily"):
            return set()  # A discovery ID groups option captures for several symbols.
        if parent in ("option-parquet", "v1"):
            return {"candles.parquet", "sha256.txt"}
        if parent == "aligned-v1":
            return {"minutes.parquet", "sha256.txt"}
        return {"manifest.json", "response.bin"}
    if parent == "nse-v1":
        return {"listings.parquet", "sha256.txt"}
    return {"manifest.json"} | {f"{name}-{method}.json" for name in SYMBOLS
                                for method in ("expiry_dates", "history_underlying_symbols")}


def _measure(kind, root):
    issues, incomplete = [], []
    result = dict(root=str(root), file_count=0, file_bytes=0, pending_bytes=0,
                  volume=None, scan_issues=issues, incomplete_captures=incomplete)

    def issue(path, reason):
        issues.append(dict(path=path.relative_to(root).as_posix(), reason=reason))

    def io_issue(path, error):
        if isinstance(error, PermissionError):
            reason = "access denied"
        elif isinstance(error, FileNotFoundError):
            reason = "path missing"
        else:
            reason = "filesystem error"
        issue(path, reason)

    try:
        if any(_linked(parent.lstat()) for parent in reversed(root.parents)):
            issue(root, "linked archive ancestor")
            return result
        info = root.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            issue(root, "expected an ordinary archive directory")
            return result
    except OSError as error:
        io_issue(root, error)
        return result
    try:
        usage = shutil.disk_usage(root)
        result["volume"] = dict(total_bytes=usage.total, free_bytes=usage.free)
    except OSError:
        issue(root, "volume capacity unavailable")

    directories = [(root, False)]
    while directories:
        folder, pending = directories.pop()
        try:
            children = sorted(folder.iterdir())
        except OSError as error:
            io_issue(folder, error)
            continue
        files = set()
        for path in children:
            marker = path.name.startswith((".pending-", ".capturing-"))
            if marker:
                incomplete.append(dict(path=path.relative_to(root).as_posix(), reason="active or interrupted capture"))
            try:
                entry = path.lstat()
            except OSError as error:
                io_issue(path, error)
                continue
            if _linked(entry) or entry.st_dev != info.st_dev:
                issue(path, "link or volume boundary skipped")
            elif stat.S_ISDIR(entry.st_mode):
                directories.append((path, pending or marker))
            elif stat.S_ISREG(entry.st_mode):
                files.add(path.name)
                result["file_count"] += 1
                result["file_bytes"] += entry.st_size
                if pending or marker:
                    result["pending_bytes"] += entry.st_size
            else:
                issue(path, "unsupported file type")
        if not pending and folder != root:
            try:
                missing = _required_files(kind, folder, files) - files
            except OSError as error:
                io_issue(folder / "manifest.json", error)
                continue
            except (ValueError, TypeError, KeyError, RecursionError):
                incomplete.append(dict(path=folder.relative_to(root).as_posix(), reason="invalid index manifest"))
                continue
            if missing:
                incomplete.append(dict(path=folder.relative_to(root).as_posix(),
                                       reason="required files unavailable", files=sorted(missing)))
    return result


def storage_capacity(roots):
    paths = {kind: Path(os.path.abspath(root)) for kind, root in roots.items()}
    for kind, path in paths.items():
        if any(path.is_relative_to(other) for label, other in paths.items() if label != kind):
            raise ValueError("Configure distinct, non-overlapping market archive roots")
    archives = {kind: _measure(kind, path) for kind, path in paths.items()}
    return dict(measured_utc=datetime.now(timezone.utc).isoformat(), archives=archives,
                measured_file_bytes=sum(a["file_bytes"] for a in archives.values()),
                measured_files=sum(a["file_count"] for a in archives.values()),
                complete=all(not a["scan_issues"] and not a["incomplete_captures"] for a in archives.values()),
                decision="NO TRADE", entries_enabled=False)

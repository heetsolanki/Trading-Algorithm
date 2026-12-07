"""Exact-minute alignment of two dated options with their verified FYERS index captures."""

import json
from datetime import date, time

import pyarrow as pa

from .archive import _read_capture, coverage, digest, publish_projection
from .calendar import Session, _ranges
from .expired_option import probe, read_verified_probe
from .history import HistoryRequest, SYMBOLS, decode_history
from .listings import DAY, verify_discovery
from .option_parquet import option_table


LISTING_CAPTURE = "4defbc35c59fb4b1eb23c6a709744b57162db0856119bd8b22af12a266464def"
SESSION = Session(date.fromisoformat(DAY), "regular", time(9, 15), time(15, 30), "MSD73126")


def _index_table(root, name, capture_id):
    folder = root / capture_id
    receipt, _ = _read_capture(folder)
    query = HistoryRequest(name, SESSION.day)
    if (receipt["source"] != "FYERS" or receipt["kind"] != "historical_index_candles"
            or receipt["request"] != query.parameters()):
        raise ValueError("Index capture has the wrong source, symbol or session")
    raw = (folder / "response.bin").read_bytes()
    if digest(raw) != receipt["raw_sha256"]:
        raise ValueError("Index response changed during verification")
    return receipt, decode_history(raw, query)[0]


def _saved_option(folder, symbol, resolution):
    if not folder.exists():
        return None
    selected = last_denial = None
    for path in sorted(folder.iterdir()):
        evidence = read_verified_probe(folder, path.name, symbol, SESSION, resolution)
        if evidence[0]["report"]["quality"] == "provider_error":
            if last_denial is None or evidence[0]["received_utc"] > last_denial[0]["received_utc"]:
                last_denial = evidence
        elif selected is not None:
            raise ValueError(f"Multiple option observations for {folder.name} require review")
        else:
            selected = evidence
    return selected or last_denial


def session_option_capture(folder, symbol, capture, resolution="1"):
    saved = _saved_option(folder, symbol, resolution)
    if capture and (saved is None or saved[0]["report"]["quality"] == "provider_error"):
        folder.parent.mkdir(parents=True, exist_ok=True)
        lock = folder.parent / (".capturing-" + folder.name)
        try:
            lock.mkdir()
        except FileExistsError:
            raise ValueError(f"Capture for {folder.name} is active or interrupted") from None
        try:
            # Another invocation may have finished between the initial read and the lock.
            saved = _saved_option(folder, symbol, resolution)
            if saved is None or saved[0]["report"]["quality"] == "provider_error":
                probe(folder, symbol, SESSION, resolution)
                saved = _saved_option(folder, symbol, resolution)
        finally:
            lock.rmdir()
    return saved


def _align(root, name, listing_id, index_id, index_meta, index, option_meta, raw):
    report = option_meta["report"]
    option_id = option_meta["capture_id"]
    result = dict(index_capture_id=index_id, option_capture_id=option_id,
                  index_received_utc=index_meta["received_utc"], option_received_utc=option_meta["received_utc"],
                  option_symbol=option_meta["request"]["symbol"], option_report=report, aligned=False)
    if report["quality"] not in {"observed", "partial", "empty"}:
        return result
    # read_verified_probe has already validated the structure, order and uniqueness.
    index_starts = index["start_utc"].cast(pa.int64()).to_pylist()
    option_starts = [row[0] for row in json.loads(raw)["candles"]]
    index_keys, option_keys = set(index_starts), set(option_starts)
    result.update(matched_minutes=len(index_keys & option_keys),
                  index_only_epoch=_ranges(index_keys - option_keys),
                  option_only_epoch=_ranges(option_keys - index_keys))
    if (report["quality"] != "observed" or report["greeks_at"] != "candle_close"
            or index_keys != option_keys or option_keys != set(SESSION.minutes())):
        return result
    option = option_table(option_meta, raw)
    option_folder = root / "option-parquet" / option_id
    result["option_parquet"] = publish_projection(option_folder, "candles.parquet", option)
    # Key the join explicitly. Only complete, unique, same-minute observations enter this table.
    positions = {epoch: i for i, epoch in enumerate(index_starts)}
    matched = index.take(pa.array([positions[epoch] for epoch in option_starts], type=pa.int64()))
    joined = option.rename_columns([c if c in ("start_utc", "available_at_utc") else "option_" + c
                                    for c in option.column_names])
    for field in ("open", "high", "low", "close", "volume"):
        joined = joined.append_column("index_" + field, matched[field])
    metadata = dict(format_version="1", source="FYERS", underlying=name, day_ist=DAY,
                    index_symbol=SYMBOLS[name], option_symbol=result["option_symbol"],
                    listing_capture_id=listing_id, index_capture_id=index_id, option_capture_id=option_id,
                    index_raw_sha256=index_meta["raw_sha256"], option_raw_sha256=option_meta["raw_sha256"],
                    availability="candle_close", sample_selection="retrospective", calendar=SESSION.circular)
    joined = joined.replace_schema_metadata(metadata)
    version = digest(json.dumps(metadata, sort_keys=True).encode())
    result["paired_parquet"] = publish_projection(root / "aligned-v1" / version, "minutes.parquet", joined)
    result["aligned"] = True
    return result


def option_session(index_root, option_root, listing_root, *, capture, listing_id=LISTING_CAPTURE):
    listing = verify_discovery(listing_root, listing_id)
    audit = coverage(index_root, requested_day=SESSION.day)
    if audit["archive_issues"] or any(s["minute_check"]["status"] != "complete" for s in audit["sessions"]):
        raise ValueError("Verify both index captures and their archive integrity before aligning options")
    by_symbol = {s["symbol"]: s for s in audit["sessions"]}
    root = option_root / "listed" / listing_id
    pairs = {}
    for name, index_symbol in SYMBOLS.items():
        symbol = listing["report"][name]["fyers_sample"]
        evidence = session_option_capture(root / name, symbol, capture)
        if evidence is None:
            pairs[name] = dict(option_symbol=symbol, aligned=False, status="missing capture")
            continue
        receipt, raw = evidence
        if receipt["report"]["quality"] == "provider_error":
            capture = False  # Preserve the denial and stop further network requests in this run.
        index_id = by_symbol[index_symbol]["capture_ids"][0]
        index_meta, index = _index_table(index_root, name, index_id)
        pairs[name] = _align(root, name, listing_id, index_id, index_meta, index, receipt, raw)
    return dict(session=DAY, listing_capture_id=listing_id, pairs=pairs,
                both_aligned=all(p["aligned"] for p in pairs.values()), decision="NO TRADE")

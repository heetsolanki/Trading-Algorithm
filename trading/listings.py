"""Dated exchange evidence and FYERS expired-contract discovery for 9 March 2026."""

import csv
import gzip
import io
import json
import re
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pyarrow as pa

from .archive import _write, digest, publish_directory, publish_projection
from .history import SDK_PATHS, SYMBOLS, _unique_keys, fetch_sdk_history


DAY = "2026-03-09"
MASTER = "NSE_FO_contract_09032026.csv.gz"
BHAV = "BhavCopy_NSE_FO_0_0_0_20260309_F_0000.csv.zip"
NSE_HASHES = {
    MASTER: "d9ed9bdafcf186fc9c9e02b9b53265f9991c8d0bfa39bf612e5bcde96bd0b79e",
    BHAV: "e9ee4895463739801876ea66f73870b149a0ad77c586b5c5ba6be42704a412e6",
}
SAMPLES = {"NIFTY": "NIFTY2631024000CE", "BANKNIFTY": "BANKNIFTY26MAR56000CE"}


def _nse_date(seconds):
    return (datetime(1980, 1, 1) + timedelta(seconds=int(seconds))).date().isoformat()


def exchange_inventory(master_rows, session_rows):
    master = {}
    for row in master_rows:
        if row["TckrSymb"] in SYMBOLS and row["FinInstrmNm"] == "OPTIDX":
            key = row["FinInstrmId"]
            if key in master:
                raise ValueError("Duplicate NSE option instrument ID in master")
            master[key] = row
    inventory = {name: {} for name in SYMBOLS}
    seen = set()
    for row in session_rows:
        if (row["TradDt"], row["BizDt"], row["Src"], row["Sgmt"]) != (DAY, DAY, "NSE", "FO"):
            raise ValueError("Wrong date, source or segment in daily NSE file")
        name = row["TckrSymb"]
        if name not in SYMBOLS or row["FinInstrmTp"] != "IDO":
            continue
        key = row["FinInstrmId"]
        symbol = row["FinInstrmNm"]
        contract = master.get(key)
        if not contract or key in seen or symbol in inventory[name]:
            raise ValueError("Missing master row or duplicate daily option")
        seen.add(key)
        side, expiry = row["OptnTp"], row["FininstrmActlXpryDt"]
        lot, strike = int(row["NewBrdLotQty"]), Decimal(row["StrkPric"])
        volume, trades = int(row["TtlTradgVol"]), int(row["TtlNbOfTxsExctd"])
        if (side not in ("CE", "PE") or not symbol.startswith(name) or not symbol.endswith(side)
                or (name, symbol, side) != (contract["TckrSymb"], contract["StockNm"], contract["OptnTp"])
                or _nse_date(contract["XpryDt"]) != expiry or not _nse_date(contract["StartDt"]) <= DAY <= expiry
                or not strike.is_finite() or strike <= 0 or strike * 100 != int(contract["StrkPric"])
                or lot <= 0 or lot != int(contract["NewBrdLotQty"]) or lot != int(contract["MinLot"])
                or min(volume, trades) < 0 or bool(volume) != bool(trades)):
            raise ValueError("Daily NSE option disagrees with contract specifications or trade counts")
        inventory[name][symbol] = dict(instrument_id=key, expiry=expiry, strike=str(strike),
                                       side=side, lot_size=lot, transactions=trades)
    for name, symbol in SAMPLES.items():
        sample = inventory[name].get(symbol)
        if not sample or not sample["transactions"]:
            raise ValueError("Selected option lacks same-day NSE trade evidence")
    return inventory


def read_exchange(root):
    sources = {}
    for name, checksum in NSE_HASHES.items():
        raw = (root / name).read_bytes()
        if digest(raw) != checksum:
            raise ValueError(f"Wrong dated NSE archive checksum for {name}")
        sources[name] = io.BytesIO(raw)
    with gzip.open(sources[MASTER], "rt", encoding="utf-8-sig", newline="") as master, \
            zipfile.ZipFile(sources[BHAV]) as archive:
        if archive.namelist() != [BHAV.removesuffix(".zip")]:
            raise ValueError("Unexpected NSE daily archive member")
        with archive.open(archive.namelist()[0]) as body:
            daily = io.TextIOWrapper(body, encoding="utf-8-sig", newline="")
            return exchange_inventory(csv.DictReader(master, strict=True), csv.DictReader(daily, strict=True))


def _summary(inventory):
    return {name: dict(daily_records=len(rows), traded=sum(r["transactions"] > 0 for r in rows.values()),
                       sample=dict(exchange_symbol=SAMPLES[name], **rows[SAMPLES[name]]))
            for name, rows in inventory.items()}


def verify_exchange(root):
    return dict(source="NSE", day=DAY, files=NSE_HASHES, underlyings=_summary(read_exchange(root)))


def project_exchange(root):
    inventory = read_exchange(root)
    schema = pa.schema([
        ("session_date", pa.date32()), ("underlying", pa.string()), ("exchange_symbol", pa.string()),
        ("instrument_id", pa.string()), ("expiry", pa.date32()), ("strike", pa.decimal128(18, 2)),
        ("side", pa.string()), ("lot_size", pa.int64()), ("transactions", pa.int64()),
    ], metadata=dict(source="NSE", format_version="1", evidence_timing="end_of_day",
                     master_sha256=NSE_HASHES[MASTER], bhavcopy_sha256=NSE_HASHES[BHAV]))
    records = []
    for name, symbols in sorted(inventory.items()):
        for symbol, row in sorted(symbols.items()):
            records.append(row | dict(session_date=date.fromisoformat(DAY), underlying=name,
                                      exchange_symbol=symbol, expiry=date.fromisoformat(row["expiry"]),
                                      strike=Decimal(row["strike"])))
    expected = pa.Table.from_pylist(records, schema=schema)
    folder = root / "projections" / "nse-v1" / NSE_HASHES[BHAV]
    return dict(source="NSE", day=DAY, **publish_projection(folder, "listings.parquet", expected))


def _requests(name, expiry):
    symbol = SYMBOLS[name]
    return [("expiry_dates", dict(symbol=symbol, range_from=DAY, range_to=expiry, date_format="1")),
            ("history_underlying_symbols", dict(symbol=symbol, expiry_date=expiry))]


def inspect_discovery(raw, name, method, expiry, rows):
    try:
        payload = json.loads(raw, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ValueError("Invalid or ambiguous FYERS discovery JSON") from None
    if not isinstance(payload, dict) or payload.get("s") != "ok" or payload.get("code") != 200:
        code = payload.get("code") if isinstance(payload, dict) else None
        detail = f" (code {code})" if type(code) is int and -9999 <= code < 0 else ""
        raise ValueError(f"FYERS {method} reported no success{detail}")
    data = payload.get("data")
    aliases = {name, SYMBOLS[name], SYMBOLS[name].split(":")[1].removesuffix("-INDEX")}
    if not isinstance(data, dict) or not isinstance(data.get("symbol"), str) or data["symbol"] not in aliases:
        raise ValueError("FYERS discovery underlying mismatch")
    is_dates = method == "expiry_dates"
    group = data.get("expiry_dates" if is_dates else "contracts")
    options = group.get("options") if isinstance(group, dict) else None
    if (not isinstance(options, list) or not all(isinstance(value, str) for value in options)
            or len(set(options)) != len(options)):
        raise ValueError("Invalid or duplicate FYERS discovery options")
    if is_dates:
        try:
            dates = [date.fromisoformat(value).isoformat() for value in options]
        except ValueError:
            raise ValueError("FYERS returned an invalid option expiry date") from None
        if (data.get("from_date") != DAY or data.get("to_date") != expiry or expiry not in options
                or dates != options or any(not DAY <= v <= expiry for v in dates)):
            raise ValueError("FYERS expiry list disagrees with requested period or selected expiry")
        return dict(option_expiries=sorted(options))
    if data.get("expiry_date") != expiry or any(not re.fullmatch(r"NSE:" + name + r"[0-9A-Z.]+(?:CE|PE)", v)
                                                for v in options):
        raise ValueError("FYERS contract list has an unexpected expiry or symbol")
    sample = "NSE:" + SAMPLES[name]
    if sample not in options:
        raise ValueError("NSE sample absent from FYERS expired contracts")
    dated = {"NSE:" + symbol for symbol, row in rows.items() if row["expiry"] == expiry}
    provider = set(options)
    return dict(fyers_sample=sample, fyers_expiry_options=len(provider),
                nse_session_options_for_expiry=len(dated), shared=len(dated & provider),
                only_in_nse_session=len(dated - provider), only_in_fyers_expiry=len(provider - dated))


def _discovery_run(root, inventory, *, capture):
    receipts, report = {}, _summary(inventory)
    for name in SYMBOLS:
        expiry = inventory[name][SAMPLES[name]]["expiry"]
        for method, params in _requests(name, expiry):
            filename = f"{name}-{method}.json"
            path = root / filename
            if capture:
                raw = fetch_sdk_history(params, method=method)
                _write(path, raw)
            else:
                raw = path.read_bytes()
            receipts[filename] = dict(method=method, endpoint="https://api-t1.fyers.in" + SDK_PATHS[method],
                                      parameters=params, sha256=digest(raw))
            report[name].update(inspect_discovery(raw, name, method, expiry, inventory[name]))
    return dict(format_version=1, session=DAY, nse_files=NSE_HASHES, fyers_responses=receipts, report=report)


def capture_discovery(root):
    inventory = read_exchange(root)
    stage = Path(tempfile.mkdtemp(dir=root, prefix=".pending-"))
    try:
        result = _discovery_run(stage, inventory, capture=True)
    except (OSError, ValueError):
        if not any(stage.iterdir()):
            stage.rmdir()
        raise
    result["completed_utc"] = datetime.now(timezone.utc).isoformat()
    manifest = json.dumps(result, sort_keys=True, indent=2).encode()
    capture_id = digest(manifest)
    _write(stage / "manifest.json", manifest)
    publish_directory(stage, root / capture_id, delays=(0.05, 0.1, 0.2, 0.5))
    return verify_discovery(root, capture_id)


def verify_discovery(root, capture_id):
    if not re.fullmatch(r"[0-9a-f]{64}", capture_id):
        raise ValueError("Invalid discovery capture ID")
    folder = root / capture_id
    manifest = (folder / "manifest.json").read_bytes()
    if digest(manifest) != capture_id:
        raise ValueError("Discovery manifest checksum mismatch")
    result = json.loads(manifest)
    expected = _discovery_run(folder, read_exchange(root), capture=False)
    if {k: v for k, v in result.items() if k != "completed_utc"} != expected:
        raise ValueError("Discovery capture disagrees with original evidence")
    return dict(capture_id=capture_id, session=DAY, report=expected["report"], decision="NO TRADE")

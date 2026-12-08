"""Compare aligned FYERS minute candles with the separately archived NSE final bhavcopy."""

import csv
import io
import json
import zipfile
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .alignment import SESSION, option_session, session_option_capture
from .archive import digest, json_digest, publish_projection
from .calendar import march_fo_expiry_schedule
from .expired_option import read_verified_probe
from .history import IST, SYMBOLS, decode_minute_rows
from .index_features import CALCULATION, simple_return
from .listings import BHAV, DAY, NSE_HASHES, SAMPLES

PRIOR_DAY = "2026-03-06"
PRIOR_BHAV = "BhavCopy_NSE_FO_0_0_0_20260306_F_0000.csv.zip"
PRIOR_SHA256 = "925bcb068f8edcce4752913f1ff1be9a1c3f522cfd2b923f06abc73cf64d4a28"


def _daily_prices(table, row, prefix="option_"):
    # NSE publishes a last traded price and a separate official close.
    return {
        "open": (table[prefix + "open"][0].as_py(), Decimal(row["OpnPric"])),
        "high": (max(table[prefix + "high"].to_pylist()), Decimal(row["HghPric"])),
        "low": (min(table[prefix + "low"].to_pylist()), Decimal(row["LwPric"])),
        "last": (table[prefix + "close"][-1].as_py(), Decimal(row["LastPric"])),
    }


def compare_day(table, row):
    volume = int(row["TtlTradgVol"])
    lot = int(row["NewBrdLotQty"])
    quantities = table["option_volume"].to_pylist()
    open_interest = table["option_open_interest"].to_pylist()
    exchange_oi = int(row["OpnIntrst"])
    checks = _daily_prices(table, row)
    checks.update(quantity=(sum(quantities), volume * lot), open_interest=(open_interest[-1], exchange_oi))
    comparisons = {field: dict(fyers=str(fyers) if fyers is not None else None, nse=str(nse),
                               matches=fyers == nse) for field, (fyers, nse) in checks.items()}
    return dict(all_match=all(v["matches"] for v in comparisons.values()), fields=comparisons,
                nse_official_close=row["ClsPric"], nse_volume_contracts=volume, lot_size=lot,
                fyers_minutes_with_non_lot_quantity=sum(q % lot != 0 for q in quantities),
                fyers_minutes_at_nse_final_oi=open_interest.count(exchange_oi),
                fyers_oi_null_minutes=open_interest.count(None))


def _exchange_rows(listing_root, filename, checksum, day, pairs, instrument_type="IDO"):
    compressed = (listing_root / filename).read_bytes()
    if digest(compressed) != checksum:
        raise ValueError("Daily NSE file checksum mismatch")
    rows = {}
    with zipfile.ZipFile(io.BytesIO(compressed)) as bundle, bundle.open(filename.removesuffix(".zip")) as data:
        for row in csv.DictReader(io.TextIOWrapper(data, encoding="utf-8-sig", newline=""), strict=True):
            symbol = "NSE:" + row["FinInstrmNm"]
            if symbol not in pairs:
                continue
            if symbol in rows or (row["TradDt"], row["BizDt"], row["Src"], row["Sgmt"], row["FinInstrmTp"]) != (
                    day, day, "NSE", "FO", instrument_type):
                raise ValueError("Ambiguous NSE row for daily reconciliation")
            rows[symbol] = row
    if rows.keys() != set(pairs):
        raise ValueError("Missing NSE sample in daily comparison")
    return rows


def minute_evidence(table, row, prior):
    identity = ("FinInstrmId", "TckrSymb", "FininstrmActlXpryDt", "StrkPric", "OptnTp", "NewBrdLotQty")
    if any(prior[key] != row[key] for key in identity):
        raise ValueError("Contract identity or lot size changed between exchange sessions")
    lot = int(row["NewBrdLotQty"])
    previous, final = int(prior["OpnIntrst"]), int(row["OpnIntrst"])
    if final - previous != int(row["ChngInOpnIntrst"]):
        raise ValueError("Prior-session OI disagrees with the exchange daily change")
    # Convert epoch milliseconds directly, independent of optional Arrow timezone packages.
    starts = [datetime.fromtimestamp(ms // 1000, IST) for ms in table["start_utc"].cast(pa.int64()).to_pylist()]
    quantities = table["option_volume"].to_pylist()
    oi = table["option_open_interest"].to_pylist()
    volume_sum = sum(quantities)
    exchange_trades = int(row["TtlNbOfTxsExctd"])
    contracts = int(row["TtlTradgVol"])
    anomalies = [dict(start_ist=t.isoformat(), quantity=q, remainder_units=q % lot)
                 for t, q in zip(starts, quantities) if q % lot]
    # A changed adjacent observation is evidence of a value change, not of feed delivery time.
    changes = [i for i in range(1, len(oi)) if None not in (oi[i-1], oi[i]) and oi[i-1] != oi[i]]
    intervals = Counter(int((starts[b] - starts[a]).total_seconds() // 60)
                        for a, b in zip(changes, changes[1:]) if None not in oi[a:b+1])
    return dict(volume_non_lot_minutes=anomalies, lot_size=lot,
                volume_basis=dict(fyers_minute_sum=volume_sum, nse_executed_trades=exchange_trades,
                                  nse_contracts=contracts, nse_contract_units=contracts * lot,
                                  matches_trade_count=volume_sum == exchange_trades,
                                  matches_contract_count=volume_sum == contracts,
                                  matches_contract_units=volume_sum == contracts * lot),
                prior_session=PRIOR_DAY, nse_prior_oi=previous, nse_final_oi=final,
                nse_change_oi=int(row["ChngInOpnIntrst"]), fyers_first_oi=oi[0], fyers_last_oi=oi[-1],
                first_oi_matches_prior=oi[0] == previous if oi[0] is not None else None,
                observed_oi_changes=len(changes), oi_change_interval_minutes=dict(sorted(intervals.items())),
                last_observed_oi_change_ist=starts[changes[-1]].isoformat() if changes else None,
                oi_null_minutes=oi.count(None))


def _daily_inputs(index_root, option_root, listing_root):
    session = option_session(index_root, option_root, listing_root, capture=False)
    if not session["both_aligned"]:
        raise ValueError("Daily comparison requires two verified, aligned option sessions")
    pairs = {pair["option_symbol"]: pair for pair in session["pairs"].values()}
    current = _exchange_rows(listing_root, BHAV, NSE_HASHES[BHAV], DAY, pairs)
    return session, pairs, current


def _projection_table(file, columns=None):
    raw = Path(file["path"]).read_bytes()
    if digest(raw) != file["parquet_sha256"]:
        raise ValueError("Aligned projection changed before daily verification")
    return pq.ParquetFile(pa.BufferReader(raw)).read(columns=columns)


def _verify_daily_prices(table, row, symbol):
    if any(source != nse for source, nse in _daily_prices(table, row).values()):
        raise ValueError(f"Daily price reconciliation failed for {symbol}")


def _expiry_listing(listing_root, listing_id, underlying):
    folder = listing_root / listing_id
    manifest = (folder / "manifest.json").read_bytes()
    if digest(manifest) != listing_id:
        raise ValueError("Discovery manifest checksum mismatch")
    filename = underlying + "-history_underlying_symbols.json"
    raw = (folder / filename).read_bytes()
    if digest(raw) != json.loads(manifest)["fyers_responses"][filename]["sha256"]:
        raise ValueError("FYERS expiry listing checksum mismatch")
    return json.loads(raw)["data"]


def _listed_future(listing_root, listing_id, call):
    symbol = "NSE:BANKNIFTY26MARFUT"
    data = _expiry_listing(listing_root, listing_id, "BANKNIFTY")
    futures = data["contracts"].get("futures")
    if not isinstance(futures, list) or futures.count(symbol) != 1 or data["expiry_date"] != call["FininstrmActlXpryDt"]:
        raise ValueError("Missing or ambiguous expiry-matched BANKNIFTY future in FYERS listing")
    row = _exchange_rows(listing_root, BHAV, NSE_HASHES[BHAV], DAY, {symbol}, instrument_type="IDF")[symbol]
    if (row["FinInstrmId"] != "51701" or row["TckrSymb"] != "BANKNIFTY"
            or row["FininstrmActlXpryDt"] != data["expiry_date"]):
        raise ValueError("NSE futures identity or expiry mismatch")
    return symbol, row


def _reference_closes(raw, paired, daily):
    # Receipt verification checked the raw layout. Optional fields do not enter price comparisons.
    candles = json.loads(raw, parse_float=Decimal)["candles"]
    table, _ = decode_minute_rows([r[:6] for r in candles], date.fromisoformat(DAY))
    if not table["start_utc"].cast(paired["start_utc"].type).equals(paired["start_utc"]):
        raise ValueError("Reference and target minute grids disagree")
    matches = {field: a == b for field, (a, b) in _daily_prices(table, daily, prefix="").items()}
    return table["close"], matches


def banknifty_future_prices(index_root, option_root, listing_root, *, capture):
    session, _, exchange = _daily_inputs(index_root, option_root, listing_root)
    pair = session["pairs"]["BANKNIFTY"]
    call = exchange[pair["option_symbol"]]
    symbol, future = _listed_future(listing_root, session["listing_capture_id"], call)
    paired = _projection_table(pair["paired_parquet"])
    _verify_daily_prices(paired, call, pair["option_symbol"])
    root = option_root / "futures" / session["listing_capture_id"]
    result = dict(session=DAY, symbol=symbol, expiry=future["FininstrmActlXpryDt"],
                  instrument_id=future["FinInstrmId"], index_capture_id=pair["index_capture_id"],
                  listing_capture_id=session["listing_capture_id"],
                  nse_daily_sha256=NSE_HASHES[BHAV], paired_parquet_sha256=pair["paired_parquet"]["parquet_sha256"],
                  reference_verified=False, decision="NO TRADE", entries_enabled=False)
    saved = session_option_capture(root / "BANKNIFTY", symbol, capture)
    if saved is None:
        return dict(result, status="missing capture")
    receipt, raw = saved
    report = receipt["report"]
    result.update(status=report["quality"], capture_id=receipt["capture_id"], raw_sha256=receipt["raw_sha256"],
                  received_utc=receipt["received_utc"], report=report)
    if report["quality"] != "observed":
        return result
    closes, matches = _reference_closes(raw, paired, future)
    result.update(matched_minutes=len(closes), nse_daily_price_matches=matches)
    if all(matches.values()):
        metadata = dict(source="FYERS", session=DAY, symbol=symbol, option_symbol=pair["option_symbol"],
                        listing_capture_id=session["listing_capture_id"], future_capture_id=receipt["capture_id"],
                        paired_parquet_sha256=result["paired_parquet_sha256"], availability="modeled candle close")
        aligned = paired.select(["start_utc", "available_at_utc", "index_close", "option_close"])
        aligned = aligned.append_column("future_close", closes).replace_schema_metadata(metadata)
        projection = publish_projection(root / "aligned-v1" / json_digest(metadata), "minutes.parquet", aligned)
        result.update(reference_verified=True, aligned_parquet=projection)
    return result


def banknifty_futures_premium(index_root, option_root, listing_root, as_of):
    """Describe the futures close less the index close on matching completed minutes."""
    if as_of.utcoffset() is None:
        raise ValueError("Futures price cutoff must include a UTC offset")
    cutoff = as_of.astimezone(timezone.utc)
    reference = banknifty_future_prices(index_root, option_root, listing_root, capture=False)
    if not reference["reference_verified"]:
        raise ValueError("Futures premium requires a verified March 9 price reference")
    file = reference["aligned_parquet"]
    fields = ["available_at_utc", "future_close", "index_close"]
    table = _projection_table(file, fields)
    rows = []
    for stamp, future, index in zip(*(table[field] for field in fields), strict=True):
        end = datetime.fromtimestamp(stamp.value // 1000, timezone.utc)
        if end > cutoff:
            break
        future, index = future.as_py(), index.as_py()
        with localcontext(CALCULATION):
            premium = future - index
        rows.append(dict(available_at_utc=end.isoformat(), future_close=str(future), index_close=str(index),
                         future_minus_index_points=str(premium)))
    return dict(format_version=1, source="FYERS", session=DAY, future_symbol=reference["symbol"],
                index_symbol=SYMBOLS["BANKNIFTY"], expiry=reference["expiry"], as_of_utc=cutoff.isoformat(),
                future_capture_id=reference["capture_id"], index_capture_id=reference["index_capture_id"],
                aligned_parquet_sha256=file["parquet_sha256"],
                availability="modeled candle close", selection="retrospective", row_count=len(rows),
                rows_sha256=json_digest(rows), rows=rows, decision="NO TRADE", entries_enabled=False)


def nifty_weekly_reference_prices(index_root, option_root, listing_root, *, capture):
    session, _, exchange = _daily_inputs(index_root, option_root, listing_root)
    listing_id = session["listing_capture_id"]
    pair = session["pairs"]["NIFTY"]
    call = exchange[pair["option_symbol"]]
    listing = _expiry_listing(listing_root, listing_id, "NIFTY")
    expiry = call["FininstrmActlXpryDt"]
    if listing["expiry_date"] != expiry:
        raise ValueError("NIFTY expiry listing disagrees with the sample call")
    # Fixed from the two dated inventories before requesting any historical reference prices.
    legs = {"23950CE": "45468", "23950PE": "45472", "24050CE": "45475", "24050PE": "45476"}
    symbols = {"NSE:NIFTY26310" + leg: leg for leg in legs}
    daily = _exchange_rows(listing_root, BHAV, NSE_HASHES[BHAV], DAY, symbols)
    for symbol, leg in symbols.items():
        row = daily[symbol]
        if (listing["contracts"]["options"].count(symbol) != 1 or row["FinInstrmId"] != legs[leg]
                or row["TckrSymb"] != "NIFTY" or row["FininstrmActlXpryDt"] != expiry
                or row["OptnTp"] != leg[-2:] or Decimal(row["StrkPric"]) != Decimal(leg[:-2])):
            raise ValueError("NIFTY reference contract disagrees with dated listings")
    paired = _projection_table(pair["paired_parquet"])
    _verify_daily_prices(paired, call, pair["option_symbol"])
    aligned = paired.select(["start_utc", "available_at_utc"])
    root = option_root / "weekly-references" / listing_id
    results = {}
    for symbol, leg in symbols.items():
        result = dict(instrument_id=legs[leg], price_verified=False)
        results[symbol] = result
        saved = session_option_capture(root / leg, symbol, capture)
        if saved is None:
            result["status"] = "missing capture"
            continue
        receipt, raw = saved
        report = receipt["report"]
        result.update(status=report["quality"], capture_id=receipt["capture_id"], raw_sha256=receipt["raw_sha256"],
                      received_utc=receipt["received_utc"])
        if report["quality"] == "provider_error":
            result["provider_code"] = report["provider_code"]
            capture = False
        if report.get("minute_check", {}).get("status") != "complete":
            continue
        closes, matches = _reference_closes(raw, paired, daily[symbol])
        result.update(matched_minutes=len(closes), nse_daily_price_matches=matches, price_verified=all(matches.values()))
        aligned = aligned.append_column(leg, closes)
    verified = all(r["price_verified"] for r in results.values())
    audit = dict(session=DAY, expiry=expiry, listing_capture_id=listing_id, nse_daily_sha256=NSE_HASHES[BHAV],
                 paired_parquet_sha256=pair["paired_parquet"]["parquet_sha256"], contracts=results,
                 prices_verified=verified, decision="NO TRADE", entries_enabled=False)
    if verified:
        metadata = dict(source="FYERS", session=DAY, expiry=expiry, listing_capture_id=listing_id,
                        paired_parquet_sha256=audit["paired_parquet_sha256"], availability="modeled candle close")
        metadata.update({symbol: r["capture_id"] for symbol, r in results.items()})
        audit["aligned_parquet"] = publish_projection(root / "aligned-v1" / json_digest(metadata), "minutes.parquet",
                                                       aligned.replace_schema_metadata(metadata))
    return audit


def nifty_closing_minute(index_root, option_root, listing_root, *, capture):
    baseline = nifty_weekly_reference_prices(index_root, option_root, listing_root, capture=False)
    contracts = baseline["contracts"]
    if any("nse_daily_price_matches" not in leg for leg in contracts.values()):
        raise ValueError("Closing-minute inspection requires all four original daily price comparisons")
    daily = _exchange_rows(listing_root, BHAV, NSE_HASHES[BHAV], DAY, contracts)
    root = option_root / "weekly-references" / baseline["listing_capture_id"]
    results = {}
    for symbol, leg in contracts.items():
        suffix = symbol.removeprefix("NSE:NIFTY26310")
        result = dict(minute_capture_id=leg["capture_id"], comparable=False)
        results[symbol] = result
        saved = session_option_capture(root / "closing-5s" / suffix, symbol, capture, resolution="5S")
        if saved is None:
            result["status"] = "missing capture"
            continue
        receipt, _ = saved
        report = receipt["report"]
        result.update(status=report["quality"], five_second_capture_id=receipt["capture_id"],
                      raw_sha256=receipt["raw_sha256"], received_utc=receipt["received_utc"], report=report)
        if report["quality"] in ("provider_error", "rejected"):
            capture = False
        if report["quality"] != "observed":
            continue
        _, minute_raw = read_verified_probe(root / suffix, leg["capture_id"], symbol, SESSION)
        minute = json.loads(minute_raw, parse_float=Decimal)["candles"][-1]
        if minute[0] != SESSION.minutes()[-1]:
            raise ValueError("Original closing minute timestamp mismatch")
        rebuilt = {field: Decimal(price) for field, price in report["ohlc"].items()}
        result.update(comparable=True, minute_ohlc_matches={
            k: rebuilt[k] == price for k, price in zip(("open", "high", "low", "close"), minute[1:5], strict=True)},
            close_minus_nse_last=str(rebuilt["close"] - Decimal(daily[symbol]["LastPric"])),
            close_matches_nse_official_close=rebuilt["close"] == Decimal(daily[symbol]["ClsPric"]))
    return dict(session=DAY, listing_capture_id=baseline["listing_capture_id"], nse_daily_sha256=NSE_HASHES[BHAV],
                window_start_epoch=SESSION.minutes()[-1], window_end_exclusive_epoch=SESSION.minutes().stop,
                comparison_complete=all(r["comparable"] for r in results.values()), contracts=results,
                prices_verified=baseline["prices_verified"], decision="NO TRADE", entries_enabled=False)


def option_pricing_inputs(index_root, option_root, listing_root):
    """Audit the two historical pricing samples and provider estimates before model selection."""
    session, pairs, exchange = _daily_inputs(index_root, option_root, listing_root)
    options = {}
    for symbol, pair in pairs.items():
        row = exchange[symbol]
        report = pair["option_report"]
        iv = "iv" if "iv" in report["columns"] else "implied_volatility"
        estimates = (iv, "delta", "gamma", "theta", "vega")
        fields = ["available_at_utc", "index_close", "option_open", "option_high", "option_low", "option_close"]
        fields.extend("option_" + field for field in estimates)
        table = _projection_table(pair["paired_parquet"], fields)
        if table["index_close"].null_count or table["option_close"].null_count:
            raise ValueError("Missing matched closing price in the pricing audit")
        _verify_daily_prices(table, row, symbol)
        columns = {f: table["option_" + f] for f in estimates}
        nulls = {f: col.null_count for f, col in columns.items()}
        if any(n != report["null_counts"][f] for f, n in nulls.items()):
            raise ValueError("Projected estimate coverage disagrees with the raw option receipt")
        complete = sum(all(value.is_valid for value in minute) for minute in zip(*columns.values(), strict=True))
        ends = table["available_at_utc"]
        options[symbol] = dict(
            index_symbol=SYMBOLS[row["TckrSymb"]], nse_instrument_id=row["FinInstrmId"],
            strike=row["StrkPric"], expiry_date=row["FininstrmActlXpryDt"], side=row["OptnTp"],
            expiry_schedule=march_fo_expiry_schedule(SESSION.day, date.fromisoformat(row["FininstrmActlXpryDt"])),
            lot_size=int(row["NewBrdLotQty"]), index_capture_id=pair["index_capture_id"],
            option_capture_id=pair["option_capture_id"], index_received_utc=pair["index_received_utc"],
            option_received_utc=pair["option_received_utc"], paired_parquet_sha256=pair["paired_parquet"]["parquet_sha256"],
            matched_minutes=table.num_rows, complete_estimate_minutes=complete, estimate_null_counts=nulls,
            greeks_at=report["greeks_at"], daily_prices_match=True,
            first_modeled_close_utc=datetime.fromtimestamp(ends[0].value // 1000, timezone.utc).isoformat(),
            last_modeled_close_utc=datetime.fromtimestamp(ends[-1].value // 1000, timezone.utc).isoformat())
    return dict(session=DAY, listing_capture_id=session["listing_capture_id"], nse_files=NSE_HASHES,
                selection="retrospective", options=options, model_status="INSUFFICIENT DATA",
                unverified_inputs=["dated discount factor", "dividend carry or expiry-matched forward",
                                   "pricing expiry instant and day count", "provider valuation price basis"],
                historical_publication_time_verified=False, entries_enabled=False, decision="NO TRADE")


def option_price_moves(index_root, option_root, listing_root, as_of):
    """Replay two retrospectively selected calls using matched, completed minute closes."""
    if as_of.utcoffset() is None:
        raise ValueError("Option price cutoff must include a UTC offset")
    as_of = as_of.astimezone(timezone.utc)
    session, _, exchange = _daily_inputs(index_root, option_root, listing_root)
    rows, inputs = [], {}
    for name, pair in session["pairs"].items():
        symbol = pair["option_symbol"]
        table = _projection_table(pair["paired_parquet"], ["start_utc", "available_at_utc", "index_close",
                                     "option_open", "option_high", "option_low", "option_close"])
        _verify_daily_prices(table, exchange[symbol], symbol)
        inputs[symbol] = dict(index_symbol=SYMBOLS[name], index_capture_id=pair["index_capture_id"],
                              option_capture_id=pair["option_capture_id"],
                              paired_parquet_sha256=pair["paired_parquet"]["parquet_sha256"])
        prior_option = prior_index = None
        for start, end, option, index in zip(*(table[c] for c in (
                "start_utc", "available_at_utc", "option_close", "index_close")), strict=True):
            # The verified option projection stores UTC timestamps in milliseconds.
            end = datetime.fromtimestamp(end.value // 1000, timezone.utc)
            if end > as_of:
                break
            start = datetime.fromtimestamp(start.value // 1000, timezone.utc)
            option, index = option.as_py(), index.as_py()
            rows.append(dict(option_symbol=symbol, index_symbol=SYMBOLS[name], start_utc=start.isoformat(),
                             available_at_utc=end.isoformat(), option_close=str(option), index_close=str(index),
                             option_return=simple_return(option, prior_option), index_return=simple_return(index, prior_index)))
            prior_option, prior_index = option, index
    rows.sort(key=lambda row: (row["available_at_utc"], row["option_symbol"]))
    return dict(format_version=1, source="FYERS", session=DAY, selection="retrospective",
                listing_capture_id=session["listing_capture_id"], inputs=inputs, nse_daily_sha256=NSE_HASHES[BHAV],
                as_of_utc=as_of.isoformat(), availability="modeled candle close", row_count=len(rows),
                rows_sha256=json_digest(rows), rows=rows, decision="NO TRADE", entries_enabled=False)


def reconcile_day(index_root, option_root, listing_root, *, inspect_minutes=False):
    session, pairs, current = _daily_inputs(index_root, option_root, listing_root)
    prior = _exchange_rows(listing_root, PRIOR_BHAV, PRIOR_SHA256, PRIOR_DAY, pairs) if inspect_minutes else {}
    results = {}
    for symbol, pair in pairs.items():
        file = pair["paired_parquet"]
        table = _projection_table(pair["paired_parquet"])
        row = current[symbol]
        results[symbol] = dict(option_capture_id=pair["option_capture_id"],
                               paired_parquet_sha256=file["parquet_sha256"], **compare_day(table, row))
        if inspect_minutes:
            results[symbol]["minute_evidence"] = minute_evidence(table, row, prior[symbol])
    provenance = dict(prior_nse_sha256=PRIOR_SHA256) if inspect_minutes else {}
    return dict(session=DAY, listing_capture_id=session["listing_capture_id"], nse_sha256=NSE_HASHES[BHAV], **provenance,
                options=results, all_match=all(r["all_match"] for r in results.values()), decision="NO TRADE")


def _compare_resolutions(minute, daily):
    comparisons = {}
    for key in ("open", "high", "low", "quantity", "open_interest"):
        field = minute["fields"][key]
        value = daily[key]
        comparisons[key] = dict(fyers_daily=value, fyers_minutes=field["fyers"], nse_final=field["nse"],
                                daily_matches_minutes=value is not None and field["fyers"] is not None
                                and Decimal(value) == Decimal(field["fyers"]),
                                daily_matches_nse=value is not None and Decimal(value) == Decimal(field["nse"]))
    close = Decimal(daily["close"])
    last = minute["fields"]["last"]
    return dict(fields=comparisons, close=dict(fyers_daily=daily["close"], fyers_minute_last=last["fyers"],
                nse_last=last["nse"], nse_official_close=minute["nse_official_close"],
                matches_minute_last=close == Decimal(last["fyers"]), matches_nse_last=close == Decimal(last["nse"]),
                matches_nse_official_close=close == Decimal(minute["nse_official_close"])))


def check_daily_source(index_root, option_root, listing_root, *, capture):
    baseline = reconcile_day(index_root, option_root, listing_root)
    results = {}
    listing_id = baseline["listing_capture_id"]
    for name, exchange_symbol in SAMPLES.items():
        symbol = "NSE:" + exchange_symbol
        minute = baseline["options"][symbol]
        folder = option_root / "daily" / listing_id / name
        evidence = session_option_capture(folder, symbol, capture, resolution="1D")
        result = dict(minute_capture_id=minute["option_capture_id"], comparable=False)
        results[symbol] = result
        if evidence is None:
            result["status"] = "missing capture"
            continue
        receipt, _ = evidence
        daily = receipt["report"]
        result.update(daily_capture_id=receipt["capture_id"], daily_raw_sha256=receipt["raw_sha256"],
                      status=daily["quality"], daily_report=daily)
        if daily["quality"] == "provider_error":
            capture = False
        if daily["quality"] in ("observed", "partial"):
            result.update(_compare_resolutions(minute, daily), comparable=daily["quality"] == "observed")
    compared = all(r["comparable"] for r in results.values())
    agree = compared and baseline["all_match"] and all(
        all(field["daily_matches_minutes"] and field["daily_matches_nse"] for field in r["fields"].values())
        and (r["close"]["matches_nse_last"] or r["close"]["matches_nse_official_close"])
        for r in results.values())
    return dict(session=DAY, listing_capture_id=listing_id, nse_sha256=baseline["nse_sha256"],
                both_daily_observed=compared, comparable_fields_agree=agree, options=results, decision="NO TRADE")

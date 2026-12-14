"""Point-in-time paired FYERS observations for the existing Stage A evaluator."""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

from .archive import digest, json_digest
from .contracts import session_contracts
from .discovery import generate_candidate_pool
from .history import IST, SYMBOLS, decode_minute_rows
from .indicators import Bar
from .live_data import executable_quote
from .schedule import DEFAULT_SQUARE_OFF, session_schedule
from .validation import DEFAULT_CRITERIA, qualify_strategy_stage_a


MINUTE = timedelta(minutes=1)


def validate_chains(chains, at):
    for name in SYMBOLS:
        chain = chains[name]
        if chain.get("is_proxy") or chain["underlying"] != name or not chain["contracts"]:
            raise ValueError("No observed option contracts")
        for row in chain["contracts"]:
            stamp = datetime.fromisoformat(row.get("observed_at_utc") or chain["observed_at_utc"])
            if not (timedelta() <= at - stamp < MINUTE and executable_quote(row, name)):
                raise ValueError("Stale or invalid book")


def record_observation(client, bars, chains, at):
    """Store one synchronized observation. Never backdate receipt to the bar close."""
    validate_chains(chains, at)
    candles = {}
    for name in SYMBOLS:
        bar = bars[name][-1]
        if not timedelta() <= at - bar.available_at_utc < MINUTE:
            raise ValueError("Stale candle")
        candles[name] = [int(bar.start_utc.timestamp()), bar.open, bar.high, bar.low, bar.close, bar.volume]
    if client.snapshot_dir is not None:
        client._save_snapshot("paired", dict(source="FYERS_HISTORY_AND_BOOK", as_of=at.isoformat(),
                                             candles=candles, chains=chains))


def load_observations(root: Path, sessions=None):
    """Only complete paired sessions through mandatory square-off can enter qualification."""
    days = {}
    rejected = 0
    master_key, master, earliest_verified = None, {}, None
    for path in sorted(root.glob("paired_*.json"), key=lambda p: (p.stat().st_mtime_ns, p.name)):
        try:
            raw = path.read_bytes()
            key = digest(raw)
            obj = json.loads(raw)
            if path.name != f"paired_{key[:16]}.json" or obj["endpoint"] != "paired":
                raise ValueError("Invalid snapshot digest")
            data = obj["payload"]
            ts = datetime.fromisoformat(data["as_of"])
            if ts.utcoffset() is None:
                raise ValueError("Observation time needs a UTC offset")
            ts = ts.astimezone(timezone.utc)
            received = datetime.fromisoformat(obj["received_utc"])
            day = ts.astimezone(IST).date()
            if sessions is not None and day.isoformat() not in sessions:
                continue
            if (data["source"] != "FYERS_HISTORY_AND_BOOK" or not timedelta() <= received - ts < MINUTE
                    or received > datetime.now(timezone.utc)):
                raise ValueError("Invalid receipt")
            schedule = session_schedule(day)
            start = ts.replace(second=0, microsecond=0) - MINUTE
            if not schedule.is_trading_day or start < schedule.open_dt() or ts.astimezone(IST).time().replace(second=0, microsecond=0) > DEFAULT_SQUARE_OFF:
                continue
            validate_chains(data["chains"], ts)
            bars, quotes = {}, {}
            for name in SYMBOLS:
                row = data["candles"][name]
                if row[0] != start.timestamp():
                    raise ValueError("Index minute mismatch")
                decode_minute_rows(json.loads(json.dumps([row]), parse_float=Decimal), day)
                bars[name] = Bar(start, ts, *row[1:])
                contracts = data["chains"][name]["contracts"]
                if {c["side"] for c in contracts} != {"CE", "PE"}:
                    raise ValueError("Missing two-sided observations")
                for c in contracts:
                    capture = c["master_sha256"]
                    if master_key != (day, capture) or ts < earliest_verified:
                        master = session_contracts(root.parent / "contracts", day, capture_id=capture, as_of=ts)
                        master_key, earliest_verified = (day, capture), ts
                    spec = master[c["symbol"]]
                    if any(spec[k] != c[k] for k in spec) or spec["expiry"] < day.isoformat():
                        raise ValueError("Contract mismatch")
                    if c["symbol"] in quotes:
                        raise ValueError("Duplicate contract")
                    quotes[c["symbol"]] = c
            minutes = days.setdefault(day, {})
            if start not in minutes or ts < minutes[start][0]:
                minutes[start] = ts, key, bars, quotes
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, ArithmeticError, OSError):
            rejected += 1

    n, b, series, hashes, complete = [], [], {}, [], []
    for day, minutes in sorted(days.items()):
        required = (datetime.combine(day, DEFAULT_SQUARE_OFF, IST) - session_schedule(day).open_dt()) // MINUTE
        if len(minutes) != required:
            continue
        complete.append(day.isoformat())
        for ts, key, bars, quotes in sorted(minutes.values()):
            n.append(bars["NIFTY"])
            b.append(bars["BANKNIFTY"])
            hashes.append(key)
            for symbol, row in quotes.items():
                series.setdefault(symbol, {})[ts] = row
    evidence = dict(sessions=complete, observations=len(hashes), sha256=json_digest(hashes))
    diagnostics = dict(valid_paired_minutes=sum(map(len, days.values())), rejected_snapshots=rejected,
                       complete_sessions=len(complete), unpaired_chain_files=len(list(root.glob("optionchain_*.json"))))
    return n, b, series, evidence, diagnostics


def assess(strategy, observations):
    n, b, series, evidence, diagnostics = observations
    # Account for the discovery pool including the optional ML challenger.
    report = qualify_strategy_stage_a(strategy, n, b, option_series=series or None, allow_bsm_proxy=False,
                                      trials_tested=len(generate_candidate_pool()) + 1)
    report.pop("qualification_sha256")
    report["evidence"] = evidence
    report["criteria"] = asdict(DEFAULT_CRITERIA)
    if not report["stage_a_eligible"]:
        report["coverage"] = diagnostics
        wf = report["walk_forward"]
        report["reason"] = (
            f"{diagnostics['complete_sessions']} complete sessions, {diagnostics['valid_paired_minutes']} valid "
            f"paired minutes, {diagnostics['rejected_snapshots']} rejected snapshots, "
            f"{wf.get('oos_trade_count', 0)}/{DEFAULT_CRITERIA.min_oos_trades_stage_a} out-of-sample trades. "
            "Collect synchronized FYERS candles and CE/PE depth for both indices in shadow mode "
            "with a verified same-day contract master every minute from open through square-off. "
            "Check missing held-contract marks and failed_checks against criteria. BSM cannot qualify."
        )
    return {**report, "qualification_sha256": json_digest(report)}

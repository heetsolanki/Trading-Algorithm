"""Observed, per-signal outcome studies. No broker or portfolio mutation."""

from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal

from .history import IST, SYMBOLS
from .indicators import build_market_intelligence
from .opportunity import score_opportunities
from .schedule import DEFAULT_SQUARE_OFF
from .session_evidence import read_paired_minutes, session_coverage, validate_chains


def research_tick(at, intel, strategies, chains, pending):
    """Follow each signal from its observed ask to an executable bid or an explicit evidence gap."""
    result = dict(kind="hypothetical_research", strategies=[], outcomes=[])
    books = {}
    try:
        validate_chains(chains, at)
        for name in SYMBOLS:
            contracts = [c for c in chains[name]["contracts"] if c.get("master_sha256") and c.get("fy_token")
                         and c.get("expiry", "") >= at.astimezone(IST).date().isoformat() and c.get("lot_size", 0) > 0]
            if {c["side"] for c in contracts} != {"CE", "PE"}:
                raise ValueError
            books[name] = {**chains[name], "contracts": contracts}
    except (KeyError, ValueError, TypeError):
        books = {}

    quotes = {c["symbol"]: c for chain in books.values() for c in chain["contracts"] + chain.get("exit_marks", [])}
    minute = at.replace(second=0, microsecond=0)
    for key, study in list(pending.items()):
        last = datetime.fromisoformat(study["last_minute"])
        if minute <= last:
            continue
        if not books and minute - last == timedelta(minutes=1):
            continue  # A fresh retry can still supply this minute's executable book.
        q = quotes.get(study["symbol"])
        outcome = None
        bid = None
        if (minute - last != timedelta(minutes=1) or not q or q["fy_token"] != study["fy_token"]
                or q["master_sha256"] != study["master_sha256"] or int(q["bid_qty"]) < study["units"]):
            outcome = "insufficient_exit_evidence"
        else:
            bid = Decimal(str(q["bid"]))
            if at.astimezone(IST).time() >= DEFAULT_SQUARE_OFF:
                outcome = "square_off"
            elif bid <= Decimal(study["stop"]):
                outcome = "stop_loss"
            elif bid >= Decimal(study["target"]):
                outcome = "target"
        if outcome:
            result["outcomes"].append(dict(**study, outcome=outcome, as_of_utc=at.isoformat(),
                                           exit_bid=str(bid) if bid is not None else None,
                                           gross_change_inr=str((bid-Decimal(study["ask"])) * study["units"])
                                           if bid is not None else None))
            del pending[key]
        else:
            study["last_minute"] = minute.isoformat()
    if not books:
        result["status"] = "insufficient_verified_books"
        return result
    result["status"] = "evaluated"
    for strategy in strategies:
        opp = score_opportunities(as_of=at, intel=intel, strategies=[strategy], option_chains=books)
        selected = opp["selected_opportunity"]
        result["strategies"].append(dict(strategy_id=strategy.strategy_id, version=strategy.version,
                                         signals=opp.get("signals_considered", []), selected=selected,
                                         eligible_options=opp.get("eligible_options"),
                                         blockers=opp["blockers"], rejections=opp.get("rejected_alternatives", [])))
        if selected:
            q = quotes[selected["option_symbol"]]
            key = f"{strategy.strategy_id}@{strategy.version}/{minute.isoformat()}"
            pending.setdefault(key, dict(strategy_id=strategy.strategy_id, version=strategy.version, symbol=q["symbol"],
                                         fy_token=q["fy_token"], master_sha256=q["master_sha256"],
                                         entry_utc=at.isoformat(), last_minute=minute.isoformat(),
                                         ask=str(q["ask"]), stop=selected["stop_bid"], target=selected["target_bid"],
                                         units=selected["lots"] * selected["lot_size"]))
    return result


def replay_partial_sessions(root, strategies):
    """Descriptive replay of incomplete days. Complete Stage A cohorts stay on the qualification path."""
    days, rejected = read_paired_minutes(root)
    reports = []
    for day, minutes in sorted(days.items()):
        detail = session_coverage(day, minutes, rejected.get(day, 0))
        if detail["complete"]:
            continue
        pending, counts = {}, Counter()
        histories = {name: [] for name in SYMBOLS}
        previous = None
        for start, (at, _, bars, quotes) in sorted(minutes.items()):
            if previous is not None and start - previous != timedelta(minutes=1):
                histories = {name: [] for name in SYMBOLS}
            previous = start
            chains = {}
            for name in SYMBOLS:
                histories[name].append(bars[name])
                rows = [c for symbol, c in quotes.items() if symbol.startswith("NSE:" + name)]
                chains[name] = dict(underlying=name, contracts=[c for c in rows if not c["exit_only"]],
                                    exit_marks=[c for c in rows if c["exit_only"]])
            intel = build_market_intelligence(histories["NIFTY"][-240:], histories["BANKNIFTY"][-240:], at)
            tick = research_tick(at, intel, strategies, chains, pending)
            for row in tick["strategies"]:
                counts["evaluations"] += 1
                counts["signals"] += len(row["signals"])
                counts["selected"] += int(bool(row["selected"]))
            counts.update(outcome["outcome"] for outcome in tick["outcomes"])
        reports.append(dict(**detail, research=dict(counts), unresolved_at_end=len(pending)))
    return reports

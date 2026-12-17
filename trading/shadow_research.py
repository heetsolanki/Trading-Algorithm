"""Observed per-signal outcomes and independent forward portfolios without broker access."""

from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal

from .archive import json_digest
from .costs import leg_charges, leg_slippage, policy_fingerprint
from .policy import APPROVED_POLICY, remaining_limits
from .history import IST, SYMBOLS
from .indicators import build_market_intelligence
from .option_confirmation import PremiumHistory
from .opportunity import score_opportunities
from .schedule import DEFAULT_SQUARE_OFF, market_phase
from .session_evidence import read_paired_minutes, session_coverage, validate_chains


def portfolio_tick(at, book, strategy, intel, books, quotes, unrestricted=None):
    """Advance one hypothetical account. A missing mandatory exit freezes its evidence."""
    day = at.astimezone(IST).date().isoformat()
    if day != book.get("day"):
        book.update(day=day, daily_net="0", completed_today=0)
    minute = at.replace(second=0, microsecond=0).isoformat()
    if book.get("last_decision") == minute:
        return
    pos = book.get("position")
    if pos:
        q = quotes.get(pos["symbol"])
        if (pos["entry_day"] != day or not q or q["fy_token"] != pos["fy_token"]
                or q["master_sha256"] != pos["master_sha256"] or q["bid_qty"] < pos["units"]
                or any(q.get(k) != v for k, v in pos.get("contract", {}).items())):
            if book.get("last_missing") != minute:
                book["last_missing"] = minute
                book["missing_marks"] = book.get("missing_marks", 0) + 1
            book["status"] = "unresolved_exit_evidence"
            return
        observed_bid, ask = Decimal(str(q["bid"])), Decimal(str(q["ask"]))
        bid = observed_bid
        reason = ("square_off" if at.astimezone(IST).time() >= DEFAULT_SQUARE_OFF else
                  "stop_loss" if bid <= Decimal(pos["stop"]) else "target" if bid >= Decimal(pos["target"]) else None)
        if not reason:
            book["status"] = "open"
            return
        if reason == "target":
            bid = Decimal(pos["target"])
        costs = (Decimal(pos["entry_cost"]) + leg_charges(bid, pos["units"], "SELL")["total_charges"]
                 + leg_slippage(bid, pos["units"], bid=observed_bid, ask=ask))
        net = (bid - Decimal(pos["ask"])) * pos["units"] - costs
        book["completed_today"] += 1
        book["daily_net"] = str(Decimal(book["daily_net"]) + net)
        book["net"] = str(Decimal(book.get("net", "0")) + net)
        book.setdefault("trades", []).append(dict(**pos, exit_reason=reason, closed_at_utc=at.isoformat(),
                                                  exit_price=str(bid), costs_inr=str(costs), net_pnl_inr=str(net)))
        book.update(position=None, status="closed", last_decision=minute)
        return
    limits = remaining_limits(Decimal(book["daily_net"]), Decimal(book.get("net", "0")))
    if (not books or not limits["available_risk"] or not market_phase(at)["entries_window_open"]
            or book["completed_today"] >= APPROVED_POLICY.max_completed_trades_per_day):
        return
    decision = unrestricted if limits == remaining_limits() else None
    if decision is None:
        decision = score_opportunities(as_of=at, intel=intel, strategies=[strategy], option_chains=books,
                                       portfolio_state={"limits": limits})
    sel = decision["selected_opportunity"]
    if not sel:
        return
    q = quotes[sel["option_symbol"]]
    bid, ask = Decimal(str(q["bid"])), Decimal(str(q["ask"]))
    units = sel["lot_size"] * sel["lots"]
    cost = leg_charges(ask, units, "BUY")["total_charges"] + leg_slippage(ask, units, bid=bid, ask=ask)
    book.update(position=dict(symbol=q["symbol"], fy_token=q["fy_token"], master_sha256=q["master_sha256"],
                              contract={k: q.get(k) for k in ("strike", "expiry", "side", "lot_size")},
                              entry_day=day, entry_utc=at.isoformat(), ask=str(ask), stop=sel["stop_bid"],
                              target=sel["target_bid"], units=units, entry_cost=str(cost),
                              regime=intel["indices"][SYMBOLS[sel["underlying"]]]["regime"].get("primary_regime"),
                              planned_loss_inr=sel["planned_loss_inr"]), status="open", last_decision=minute)


def research_tick(at, intel, strategies, chains, pending, portfolios=None):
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
    decisions = {}
    result["status"] = "evaluated" if books else "insufficient_verified_books"
    dual_rejections = {}
    for strategy in (strategies if books else ()):
        opp = score_opportunities(as_of=at, intel=intel, strategies=[strategy], option_chains=books)
        decisions[strategy.strategy_id] = opp
        selected = opp["selected_opportunity"]
        result["strategies"].append(dict(strategy_id=strategy.strategy_id, version=strategy.version,
                                         confirmations=opp.get("confirmations", []),
                                         signals=opp.get("signals_considered", []), selected=selected,
                                         eligible_options=opp.get("eligible_options"),
                                         blockers=opp["blockers"], rejections=opp.get("rejected_alternatives", [])))
        if getattr(strategy, "confirmation", None):
            dual_rejections[(strategy.baseline_id, strategy.version)] = {
                r["symbol"]: r["confirmation"] for r in opp["rejected_alternatives"] if "confirmation" in r}
        if selected:
            q = quotes[selected["option_symbol"]]
            key = f"{strategy.strategy_id}@{strategy.version}/{minute.isoformat()}"
            pending.setdefault(key, dict(strategy_id=strategy.strategy_id, version=strategy.version, symbol=q["symbol"],
                                         fy_token=q["fy_token"], master_sha256=q["master_sha256"],
                                         entry_utc=at.isoformat(), last_minute=minute.isoformat(),
                                         ask=str(q["ask"]), stop=selected["stop_bid"], target=selected["target_bid"],
                                         units=selected["lots"] * selected["lot_size"]))
    if portfolios is not None:
        for strategy in strategies:
            cohort = json_digest(dict(parameters=strategy.parameters, policy=policy_fingerprint()))
            key = f"{strategy.strategy_id}@{strategy.version}/{cohort}"
            book = portfolios.setdefault(key, dict(strategy_id=strategy.strategy_id, version=strategy.version,
                                                   cohort=cohort))
            portfolio_tick(at, book, strategy, intel, books, quotes, decisions.get(strategy.strategy_id))
    for study in pending.values():
        if study["entry_utc"] == at.isoformat():
            rejected = dual_rejections.get((study["strategy_id"], study["version"]), {}).get(study["symbol"])
            if rejected:
                study["dual_rejection_at_entry"] = rejected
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
        history = PremiumHistory()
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
            tick = research_tick(at, intel, strategies, history.observe(at, chains), pending)
            for row in tick["strategies"]:
                counts["evaluations"] += 1
                counts["signals"] += len(row["signals"])
                counts["selected"] += int(bool(row["selected"]))
            counts.update(outcome["outcome"] for outcome in tick["outcomes"])
        reports.append(dict(**detail, research=dict(counts), unresolved_at_end=len(pending)))
    return reports

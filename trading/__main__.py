import argparse
import json
import sys
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from .archive import coverage, save_capture
from .alignment import option_session
from .contracts import fetch_contracts, verify_contracts
from .expired_option import probe, verify_probe
from .history import SYMBOLS, HistoryRequest, fetch_history
from .listings import capture_discovery, project_exchange, verify_discovery, verify_exchange
from .option_parquet import project_option
from .option_daily import check_daily_source, reconcile_day
from .policy import APPROVED_POLICY
from .replay import BAR_MINUTES, replay_index_prices


def main(argv=None):
    parser = argparse.ArgumentParser(description="Stage 1 historical data workstation")
    parser.add_argument("--archive", type=Path, default=Path("var/history"))
    parser.add_argument("--master-archive", type=Path, default=Path("var/contracts"))
    parser.add_argument("--option-archive", type=Path, default=Path("var/expired-options"))
    parser.add_argument("--listing-archive", type=Path, default=Path("var/listings/2026-03-09"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Show policy and audit local capture integrity")
    commands.add_parser("fetch-contracts", help="Archive the public FYERS NSE F&O symbol master")
    commands.add_parser("verify-nse-listings", help="Verify the March 9 exchange contract evidence offline")
    commands.add_parser("project-nse-listings", help="Publish or verify the dated NSE option inventory offline")
    commands.add_parser("capture-listed-options", help="Cross-check two dated NSE calls with FYERS")
    commands.add_parser("capture-option-session", help="Fetch missing March 9 calls and check index alignment")
    commands.add_parser("verify-option-session", help="Reproduce the March 9 option/index alignment offline")
    commands.add_parser("verify-option-day", help="Compare option minute aggregates with the dated NSE report")
    commands.add_parser("inspect-option-minutes", help="Locate volume anomalies and measure observed OI changes offline")
    commands.add_parser("capture-daily-options", help="Fetch missing FYERS daily bars and compare all three sources")
    commands.add_parser("verify-daily-options", help="Reproduce the FYERS minute, daily and NSE comparison offline")
    listings = commands.add_parser("verify-listed-options", help="Repeat the two-source contract check offline")
    listings.add_argument("capture_id")
    commands.add_parser("probe-expired-option", help="Check FYERS history for one documented expired option")
    option = commands.add_parser("verify-expired-option", help="Reproduce a local option probe offline")
    option.add_argument("capture_id")
    projection = commands.add_parser("project-expired-option", help="Publish or verify dated option Parquet offline")
    projection.add_argument("capture_id")
    contracts = commands.add_parser("verify-contracts", help="Reproduce a dated contract inventory offline")
    contracts.add_argument("capture_id")
    verify = commands.add_parser("verify-session", help="Audit calendar and both underlying captures offline")
    verify.add_argument("day", type=date.fromisoformat)
    replay = argparse.ArgumentParser(add_help=False)
    replay.add_argument("day", type=date.fromisoformat)
    replay.add_argument("--as-of", required=True, type=datetime.fromisoformat, help="ISO timestamp with UTC offset")
    replay.add_argument("--bar-minutes", type=int, choices=BAR_MINUTES, default=1)
    commands.add_parser("replay-index-prices", parents=[replay], help="Replay verified index OHLC through an inclusive cutoff")
    commands.add_parser("catalog-index-replay", parents=[replay], help="Record verified index replay inputs in local PostgreSQL")
    catalog_check = commands.add_parser("verify-catalog-replay", help="Reproduce a pinned PostgreSQL replay receipt")
    catalog_check.add_argument("replay_id")
    fetch = commands.add_parser("fetch-history", help="Capture one prior date of index minute bars")
    fetch.add_argument("underlying", choices=SYMBOLS)
    fetch.add_argument("day", type=date.fromisoformat, help="Indian civil date YYYY-MM-DD")
    args = parser.parse_args(argv)
    code = 0
    try:
        if args.command == "catalog-index-replay":
            from .catalog import catalog_replay
            result = catalog_replay(args.archive, args.day, args.as_of, args.bar_minutes)
        elif args.command == "verify-catalog-replay":
            from .catalog import verify_catalog_replay
            result = verify_catalog_replay(args.archive, args.replay_id)
        elif args.command == "replay-index-prices":
            result = replay_index_prices(args.archive, args.day, args.as_of, args.bar_minutes)
        elif args.command in ("capture-daily-options", "verify-daily-options"):
            result = check_daily_source(args.archive, args.option_archive, args.listing_archive,
                                        capture=args.command == "capture-daily-options")
            code = int(not result["comparable_fields_agree"])
        elif args.command in ("verify-option-day", "inspect-option-minutes"):
            result = reconcile_day(args.archive, args.option_archive, args.listing_archive,
                                   inspect_minutes=args.command == "inspect-option-minutes")
            code = int(not result["all_match"])
        elif args.command in ("capture-option-session", "verify-option-session"):
            result = option_session(args.archive, args.option_archive, args.listing_archive,
                                    capture=args.command == "capture-option-session")
            code = int(not result["both_aligned"])
        elif args.command == "verify-nse-listings":
            result = verify_exchange(args.listing_archive)
        elif args.command == "project-nse-listings":
            result = project_exchange(args.listing_archive)
        elif args.command == "capture-listed-options":
            result = capture_discovery(args.listing_archive)
        elif args.command == "verify-listed-options":
            result = verify_discovery(args.listing_archive, args.capture_id)
        elif args.command == "project-expired-option":
            result = project_option(args.option_archive, args.capture_id)
        elif args.command in ("probe-expired-option", "verify-expired-option"):
            result = (probe(args.option_archive) if args.command == "probe-expired-option"
                      else verify_probe(args.option_archive, args.capture_id))
            code = int(result["report"]["quality"] != "observed")
        elif args.command == "fetch-contracts":
            result = fetch_contracts(args.master_archive)
            code = int(result["quality"] != "observed")
        elif args.command == "verify-contracts":
            result = verify_contracts(args.master_archive, args.capture_id)
        elif args.command == "fetch-history":
            query = HistoryRequest(args.underlying, args.day)
            result = save_capture(args.archive, query, fetch_history(query))
            audit = coverage(args.archive)
            session = next((s for s in audit["sessions"] if result["capture_id"] in s["capture_ids"]), None)
            result["session_quality"] = session["quality"] if session else "unreadable"
            result["minute_check"] = session["minute_check"] if session else {"status": "unverified"}
            result["archive_issues"] = audit["archive_issues"]
            code = int(result["minute_check"]["status"] not in {"complete", "closed"} or bool(audit["archive_issues"]))
        elif args.command == "verify-session":
            audit = coverage(args.archive, requested_day=args.day)
            complete = not audit["archive_issues"] and all(
                s["minute_check"]["status"] == "complete" for s in audit["sessions"])
            result = dict(decision="NO TRADE", entries_enabled=False, both_indices_complete=complete, **audit)
            code = int(not complete)
        else:
            result = dict(stage="development", decision="NO TRADE", entries_enabled=False,
                          policy=asdict(APPROVED_POLICY), coverage=coverage(args.archive),
                          option_evidence="INSUFFICIENT DATA")
            audit = result["coverage"]
            code = int(bool(audit["archive_issues"]) or
                       any(s["minute_check"]["status"] not in {"complete", "closed"} for s in audit["sessions"]))
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())

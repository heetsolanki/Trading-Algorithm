import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .archive import coverage, save_capture
from .contracts import fetch_contracts, verify_contracts
from .history import SYMBOLS, HistoryRequest, fetch_history
from .policy import APPROVED_POLICY


def main(argv=None):
    parser = argparse.ArgumentParser(description="Stage 1 historical data workstation")
    parser.add_argument("--archive", type=Path, default=Path("var/history"))
    parser.add_argument("--master-archive", type=Path, default=Path("var/contracts"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Show policy and audit local capture integrity")
    commands.add_parser("fetch-contracts", help="Archive the public FYERS NSE F&O symbol master")
    contracts = commands.add_parser("verify-contracts", help="Reproduce a dated contract inventory offline")
    contracts.add_argument("capture_id")
    verify = commands.add_parser("verify-session", help="Audit calendar and both underlying captures offline")
    verify.add_argument("day", type=date.fromisoformat)
    fetch = commands.add_parser("fetch-history", help="Capture one prior date of index minute bars")
    fetch.add_argument("underlying", choices=SYMBOLS)
    fetch.add_argument("day", type=date.fromisoformat, help="Indian civil date YYYY-MM-DD")
    args = parser.parse_args(argv)
    code = 0
    try:
        if args.command == "fetch-contracts":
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

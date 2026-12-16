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
from .option_daily import (banknifty_future_prices, banknifty_futures_premium, check_daily_source, nifty_closing_minute,
                           nifty_weekly_reference_prices, option_price_moves, option_pricing_inputs, reconcile_day)
from .policy import APPROVED_POLICY
from .replay import BAR_MINUTES, replay_index_prices


def main(argv=None):
    parser = argparse.ArgumentParser(description="Stage 1 historical data workstation")
    parser.add_argument("--archive", type=Path, default=Path("var/history"))
    parser.add_argument("--master-archive", type=Path, default=Path("var/contracts"))
    parser.add_argument("--option-archive", type=Path, default=Path("var/expired-options"))
    parser.add_argument("--listing-archive", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Show policy and audit local capture integrity")
    portfolio = commands.add_parser("portfolio-risk-status", help="Inspect the local portfolio ledger and risk stops")
    portfolio.add_argument("--initialize", action="store_true", help="Install the ledger without seeding account data")
    closing = commands.add_parser("portfolio-close-report", help="Inspect reconciled close observations for an IST session")
    closing.add_argument("session", type=date.fromisoformat)
    paper = commands.add_parser("megabull-readonly", help="Inspect the paper account's orders and positions")
    paper.add_argument("--verify", metavar="RECEIPT", help="Verify an existing read receipt offline")
    commands.add_parser("index-experiment-plan", help="Show the registered development experiment and session splits")
    family = commands.add_parser("index-sensitivity-fixture", help="Score every predeclared variant on the pinned software fixture")
    family_view = family.add_mutually_exclusive_group()
    family_view.add_argument("--plan", action="store_true", help="Show the frozen family without reading fixture closes")
    family_view.add_argument("--by-regime", action="store_true", help="Break down fixture errors by anchor-time volatility")
    family_view.add_argument("--comparison-plan", action="store_true", help="Show the paired-session protocol without scoring")
    family_view.add_argument("--compare-sessions", action="store_true", help="Compare all fixture candidates and references by session")
    commands.add_parser("experiment-attempts", help="List recorded development attempts and unlinked reports")
    commands.add_parser("holdout-status", help="Inspect final holdout declarations and use without accessing market data")
    declaration = commands.add_parser("declare-holdout", help="Register a frozen final holdout metadata manifest")
    declaration.add_argument("manifest", type=Path, help="UTF-8 JSON manifest")

    experiment = commands.add_parser(
        "index-experiment",
        help="Run the registered index return-sign development experiment",
    )
    experiment.add_argument(
        "--record",
        action="store_true",
        help="Record the attempt before evaluation and save its outcome in the local audit catalog",
    )

    qualification = commands.add_parser(
        "strategy-qualification",
        help="Assess a registered development strategy experiment",
    )
    qualification.add_argument(
        "experiment_sha256",
        help="SHA-256 identifier of the registered experiment",
    )
    qualification_action = qualification.add_mutually_exclusive_group()
    qualification_action.add_argument("--record", action="store_true", help="Save the computed qualification assessment")
    qualification_action.add_argument("--history", action="store_true", help="Read the assessments saved for this experiment")
    decision = commands.add_parser("offline-decision", help="Assess the registered research candidate at a completed index bar")
    decision.add_argument("--as-of", required=True, type=datetime.fromisoformat, help="Development-session cutoff with UTC offset")
    decision.add_argument("--inspect-lot", metavar="NSE_SYMBOL", help="Inspect dated one-lot evidence for a reviewed March 9 call")
    decision.add_argument("--record", action="store_true", help="Save the reproducible decision in the local audit catalog")
    commands.add_parser("storage-report", help="Measure market archive file sizes and available volume space")
    commands.add_parser("fetch-contracts", help="Archive the public FYERS NSE F&O symbol master")
    commands.add_parser("verify-nse-listings", help="Verify the March 9 exchange contract evidence offline")
    commands.add_parser("project-nse-listings", help="Publish or verify the dated NSE option inventory offline")
    commands.add_parser("capture-listed-options", help="Cross-check two dated NSE calls with FYERS")
    commands.add_parser("capture-option-session", help="Fetch missing March 9 calls and check index alignment")
    commands.add_parser("verify-option-session", help="Reproduce the March 9 option/index alignment offline")
    commands.add_parser("verify-option-day", help="Compare option minute aggregates with the dated NSE report")
    commands.add_parser("audit-option-pricing-inputs", help="Audit contract terms, prices and IV/Greek coverage offline")
    commands.add_parser("capture-banknifty-future", help="Capture the March 9 price reference for the March 30 BANKNIFTY call")
    commands.add_parser("verify-banknifty-future", help="Verify the March 9 BANKNIFTY futures price reference offline")
    premium = commands.add_parser("banknifty-futures-premium", help="Replay the March 9 futures close less the underlying index close")
    premium.add_argument("--as-of", required=True, type=datetime.fromisoformat, help="Inclusive timestamp with UTC offset")
    commands.add_parser("capture-nifty-weekly-references", help="Capture the four independent NIFTY weekly reference options")
    commands.add_parser("verify-nifty-weekly-references", help="Verify the four March 9 NIFTY reference price series offline")
    commands.add_parser("capture-nifty-closing-minute", help="Capture five-second prices for the four disputed closing minutes")
    commands.add_parser("inspect-nifty-closing-minute", help="Compare the saved five-second, minute and NSE final prices offline")
    moves = commands.add_parser("option-price-moves", help="Replay March 9 call and underlying minute returns offline")
    moves.add_argument("--as-of", required=True, type=datetime.fromisoformat, help="Inclusive timestamp with UTC offset")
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
    timeline = argparse.ArgumentParser(add_help=False)
    timeline.add_argument("replay_ids", nargs="+")
    timeline.add_argument("--as-of", type=datetime.fromisoformat, required=True, help="ISO timestamp with UTC offset")
    commands.add_parser("replay-catalog-sessions", parents=[timeline], help="Replay pinned index sessions through an inclusive cutoff")
    commands.add_parser("index-returns", parents=[timeline], help="Calculate within-session close-to-close returns")
    commands.add_parser("index-realized-volatility", parents=[timeline], help="Measure intraday realized volatility from verified index prices")
    pairs = commands.add_parser("index-relationships", parents=[timeline], help="Describe synchronized index returns")
    pairs.add_argument("--window-bars", type=int, required=True)
    outcomes = commands.add_parser("index-outcomes", parents=[timeline], help="Report matured same-session index returns")
    outcomes.add_argument("--horizon-minutes", required=True, type=int)
    research = argparse.ArgumentParser(add_help=False, parents=[timeline])
    research.add_argument("--horizon-minutes", required=True, type=int)
    research.add_argument("--window-bars", required=True, type=int)
    commands.add_parser("index-research-rows", parents=[research], help="Pair historical anchor features with matured returns")
    baseline = commands.add_parser("index-baseline", parents=[research], help="Score fixed index return references on later sessions")
    baseline.add_argument("--non-overlapping", action="store_true", help="Score from the first eligible anchor at disjoint intervals within each session")
    commands.add_parser("reconcile-index-archive", help="Compare every index capture with the local PostgreSQL catalog")
    register = commands.add_parser("register-index-capture", help="Register one verified index receipt by capture ID")
    register.add_argument("capture_id")
    backup = commands.add_parser("backup-index-replay", help="Copy one verified catalog record and its market evidence")
    backup.add_argument("replay_id")
    backup.add_argument("destination", type=Path)
    restore = commands.add_parser("restore-index-replay", help="Recover an index replay into a separate archive and database")
    restore.add_argument("backup", type=Path)
    restore.add_argument("backup_sha256")
    restore.add_argument("destination", type=Path)
    fetch = commands.add_parser("fetch-history", help="Capture one prior date of index minute bars")
    fetch.add_argument("underlying", choices=SYMBOLS)
    fetch.add_argument("day", type=date.fromisoformat, help="Indian civil date YYYY-MM-DD")
    doctor_cmd = commands.add_parser("doctor", help="Check Python, dependencies, archives, PostgreSQL, and credentials")
    doctor_cmd.add_argument("--no-db", action="store_true", help="Skip PostgreSQL connectivity check")
    dash_cmd = commands.add_parser("dashboard", help="Launch the local browser dashboard")
    dash_cmd.add_argument("--host", default="127.0.0.1")
    dash_cmd.add_argument("--port", type=int, default=8765)
    dash_cmd.add_argument("--no-browser", action="store_true")
    disc_cmd = commands.add_parser("discover-strategies", help="Discover and rank candidate strategies on archived sessions")
    disc_cmd.add_argument("--allow-bsm-proxy", action="store_true", help="Use disclosed BSM option proxy when option quotes are absent")
    bt_cmd = commands.add_parser("backtest-strategy", help="Backtest a built-in strategy on archived sessions")
    bt_cmd.add_argument("strategy_id")
    bt_cmd.add_argument("--allow-bsm-proxy", action="store_true")
    qual_cmd = commands.add_parser("qualify-strategy", help="Run Stage A qualification checks on a strategy")
    qual_cmd.add_argument("strategy_id")
    qual_cmd.add_argument("--allow-bsm-proxy", action="store_true")
    commands.add_parser("research-status", help="Read current qualification progress from the local dashboard")
    commands.add_parser("replay-paired-research", help="Replay verified incomplete sessions for descriptive signal research")
    intel_cmd = commands.add_parser("market-intelligence", help="Compute multi-timeframe Market Intelligence on archived sessions")
    intel_cmd.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    bk_sys = commands.add_parser("backup-system", help="Back up market archives and PostgreSQL audit state")
    bk_sys.add_argument("destination", type=Path)
    rs_sys = commands.add_parser("restore-system", help="Verify and restore a full system backup")
    rs_sys.add_argument("backup", type=Path)
    rs_sys.add_argument("backup_sha256")
    rs_sys.add_argument("destination", type=Path)
    rs_sys.add_argument("--restore-db", action="store_true", help="Also restore PostgreSQL audit tables into PGDATABASE")
    run_cmd = commands.add_parser("run-session", help="Run an autonomous shadow or paper session replay/check")
    run_cmd.add_argument("--mode", choices=("shadow", "paper"), default="shadow")
    run_cmd.add_argument("--day", type=date.fromisoformat, help="Optional archived session date to replay in shadow mode")
    run_cmd.add_argument("--live", action="store_true", help="Poll live FYERS quotes/option-chain during market session")
    run_cmd.add_argument("--ticks", type=int, default=None, help="Explicit bounded scheduler cycles (default continuous)")
    run_cmd.add_argument("--interval-seconds", type=int, default=60, help="Seconds between live polling ticks")
    tg_setup = commands.add_parser("telegram-setup", help="Discover your private Telegram chat_id and user_id after sending /start")
    tg_setup.add_argument("--timeout", type=int, default=25)
    commands.add_parser("telegram-test", help="Send an explicit Telegram connectivity test message without trading")
    args = parser.parse_args(argv)
    if args.listing_archive is None:
        args.listing_archive = Path("var/listings" if args.command == "storage-report" else "var/listings/2026-03-09")
    code = 0
    try:
        if args.command == "megabull-readonly":
            from .megabull import capture_reads, verify_reads
            root = Path("var/megabull")
            result = verify_reads(root, args.verify) if args.verify is not None else capture_reads(root)
            code = int(not result["both_reads_verified"])
        elif args.command == "portfolio-close-report":
            from .portfolio import close_report
            result = close_report(args.session)
            code = int(result["status"] != "flat at observation" or bool(result["close_review_required"]))
        elif args.command == "portfolio-risk-status":
            from .portfolio import portfolio_status
            result = portfolio_status(initialize=args.initialize)
        elif args.command == "offline-decision":
            from .offline_decision import offline_decision
            result = offline_decision(args.archive, args.as_of, lot_symbol=args.inspect_lot, listing_root=args.listing_archive)
            if args.record:
                from .catalog import record_offline_decision
                record_offline_decision(result)
        elif args.command == "holdout-status":
            from .holdout import holdout_status
            result = holdout_status()
        elif args.command == "declare-holdout":
            from .history import _unique_keys
            from .holdout import declare_holdout
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
            result = dict(plan_sha256=declare_holdout(manifest), decision="NO TRADE", entries_enabled=False)
        elif args.command == "index-experiment-plan":
            from .index_experiment import experiment_plan
            result = experiment_plan()
        elif args.command == "index-sensitivity-fixture":
            from .index_comparison import compare_family_fixture, comparison_protocol
            from .index_sensitivity import score_sensitivity_fixture, sensitivity_plan
            if args.comparison_plan:
                result = comparison_protocol()
            elif args.compare_sessions:
                result = compare_family_fixture()
            else:
                result = sensitivity_plan() if args.plan else score_sensitivity_fixture(by_regime=args.by_regime)

        elif args.command == "index-experiment":
            from .index_experiment import run_experiment, run_recorded_experiment

            result = run_recorded_experiment(args.archive) if args.record else run_experiment(args.archive)
        elif args.command == "experiment-attempts":
            from .catalog import experiment_attempt_history

            result = experiment_attempt_history()

        elif args.command == "strategy-qualification":
            from .qualification import assess_registered_experiment, qualification_history

            if args.history:
                result = qualification_history(args.experiment_sha256)
            else:
                result = assess_registered_experiment(args.experiment_sha256, record=args.record)
        elif args.command == "storage-report":
            from .storage import storage_capacity
            result = storage_capacity(dict(index_history=args.archive, contracts=args.master_archive,
                                           expired_options=args.option_archive, listings=args.listing_archive))
            code = int(not result["complete"])
        elif args.command == "register-index-capture":
            from .catalog import register_index_capture
            result = register_index_capture(args.archive, args.capture_id)
        elif args.command == "reconcile-index-archive":
            from .catalog import reconcile_index_archive
            result = reconcile_index_archive(args.archive)
            code = int(not result["catalog_matches_archive"])
        elif args.command == "backup-index-replay":
            from .recovery import backup_replay
            result = backup_replay(args.archive, args.replay_id, args.destination)
        elif args.command == "restore-index-replay":
            from .recovery import restore_replay
            result = restore_replay(args.backup, args.backup_sha256, args.destination)
        elif args.command == "catalog-index-replay":
            from .catalog import catalog_replay
            result = catalog_replay(args.archive, args.day, args.as_of, args.bar_minutes)
        elif args.command == "verify-catalog-replay":
            from .catalog import verify_catalog_replay
            result = verify_catalog_replay(args.archive, args.replay_id)
        elif args.command in ("replay-catalog-sessions", "index-returns", "index-relationships", "index-realized-volatility",
                              "index-outcomes", "index-research-rows", "index-baseline"):
            from .catalog import replay_catalog_sessions
            result = replay_catalog_sessions(args.archive, args.replay_ids, args.as_of)
            if args.command == "index-realized-volatility":
                from .index_features import index_realized_volatility
                result = index_realized_volatility(result)
            elif args.command in ("index-research-rows", "index-baseline"):
                from .index_outcomes import index_research_rows
                result = index_research_rows(result, args.window_bars, args.horizon_minutes)
                if args.command == "index-baseline":
                    from .index_baseline import index_baseline
                    result = index_baseline(result, non_overlapping=args.non_overlapping)
            elif args.command == "index-outcomes":
                from .index_outcomes import realized_index_returns
                result = realized_index_returns(result, args.horizon_minutes)
            elif args.command in ("index-returns", "index-relationships"):
                from .index_features import index_relationships, index_returns
                result = index_returns(result)
                if args.command == "index-relationships":
                    result = index_relationships(result, args.window_bars)
        elif args.command == "replay-index-prices":
            result = replay_index_prices(args.archive, args.day, args.as_of, args.bar_minutes)
        elif args.command in ("capture-daily-options", "verify-daily-options"):
            result = check_daily_source(args.archive, args.option_archive, args.listing_archive,
                                        capture=args.command == "capture-daily-options")
            code = int(not result["comparable_fields_agree"])
        elif args.command == "option-price-moves":
            result = option_price_moves(args.archive, args.option_archive, args.listing_archive, args.as_of)
        elif args.command == "audit-option-pricing-inputs":
            result = option_pricing_inputs(args.archive, args.option_archive, args.listing_archive)
        elif args.command == "banknifty-futures-premium":
            result = banknifty_futures_premium(args.archive, args.option_archive, args.listing_archive, args.as_of)
        elif args.command in ("capture-banknifty-future", "verify-banknifty-future"):
            result = banknifty_future_prices(args.archive, args.option_archive, args.listing_archive,
                                             capture=args.command == "capture-banknifty-future")
            code = int(not result["reference_verified"])
        elif args.command in ("capture-nifty-weekly-references", "verify-nifty-weekly-references"):
            result = nifty_weekly_reference_prices(args.archive, args.option_archive, args.listing_archive,
                                                   capture=args.command == "capture-nifty-weekly-references")
            code = int(not result["prices_verified"])
        elif args.command in ("capture-nifty-closing-minute", "inspect-nifty-closing-minute"):
            result = nifty_closing_minute(args.archive, args.option_archive, args.listing_archive,
                                          capture=args.command == "capture-nifty-closing-minute")
            code = int(not result["comparison_complete"])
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
        elif args.command == "doctor":
            from .doctor import run_diagnostics
            result = run_diagnostics(archive_root=args.archive, check_db=not args.no_db)
            code = int(not result["healthy"])
        elif args.command == "dashboard":
            from .dashboard import serve_dashboard
            serve_dashboard(host=args.host, port=args.port, open_browser=not args.no_browser, archive_root=args.archive)
            return 0
        elif args.command == "research-status":
            from http.client import HTTPConnection, HTTPException
            dashboard = HTTPConnection("127.0.0.1", 8765, timeout=30)
            try:
                dashboard.request("GET", "/api/strategies")
                response = dashboard.getresponse()
                if response.status != 200:
                    raise ValueError("Local research status unavailable")
                result = json.loads(response.read())
                if "policy_sha256" not in result:
                    raise ValueError("Local dashboard predates risk-policy verification")
            except (OSError, HTTPException):
                raise ValueError("Research status requires the local dashboard on port 8765") from None
            finally:
                dashboard.close()
        elif args.command == "replay-paired-research":
            from .config import PROJECT_ROOT
            from .shadow_research import replay_partial_sessions
            from .strategies import default_strategies
            result = replay_partial_sessions(PROJECT_ROOT / "var" / "live", default_strategies())
        elif args.command == "qualify-strategy":
            from .runtime import TradingRuntime, session_owner
            from .config import PROJECT_ROOT
            with session_owner(PROJECT_ROOT / "var"):
                rt = TradingRuntime(var_root=PROJECT_ROOT / "var")
                rt.load_qualifications()
                strategy = next((s for s in rt.strategies if s.strategy_id == args.strategy_id), None)
                if strategy is None:
                    raise ValueError("Unknown strategy ID")
                result = rt.qualify([strategy])[args.strategy_id]
        elif args.command in ("discover-strategies", "backtest-strategy"):
            from datetime import time as dt_time
            from .backtester import run_backtest
            from .discovery import discover_candidates
            from .history import IST
            from .indicators import parse_bars
            from .strategies import default_strategies

            audit = coverage(args.archive)
            complete_days = sorted({s["day_ist"] for s in audit["sessions"] if s["minute_check"]["status"] == "complete"})
            n_bars, b_bars = [], []
            for d_str in complete_days:
                d_obj = date.fromisoformat(d_str)
                rep = replay_index_prices(args.archive, d_obj, datetime.combine(d_obj, dt_time(15, 30), IST), 1)
                n_bars.extend(parse_bars(rep["events"], SYMBOLS["NIFTY"]))
                b_bars.extend(parse_bars(rep["events"], SYMBOLS["BANKNIFTY"]))
            if args.command == "discover-strategies":
                disc = discover_candidates(n_bars, b_bars, allow_bsm_proxy=args.allow_bsm_proxy)
                result = {k: v for k, v in disc.items() if k != "runs"}
            else:
                strat_map = {s.strategy_id: s for s in default_strategies()}
                if args.strategy_id not in strat_map:
                    raise ValueError(f"Unknown strategy ID: {args.strategy_id}")
                strat = strat_map[args.strategy_id]
                result = run_backtest(strat, n_bars, b_bars, allow_bsm_proxy=args.allow_bsm_proxy)
        elif args.command == "market-intelligence":
            from .history import IST
            from .indicators import build_market_intelligence, parse_bars
            day_ist = args.as_of.astimezone(IST).date()
            rep = replay_index_prices(args.archive, day_ist, args.as_of, 1)
            n_bars = parse_bars(rep["events"], SYMBOLS["NIFTY"])
            b_bars = parse_bars(rep["events"], SYMBOLS["BANKNIFTY"])
            result = build_market_intelligence(n_bars, b_bars, args.as_of)
        elif args.command == "backup-system":
            from .backup import backup_full_system
            from . import catalog
            import os
            factory = catalog.database if os.environ.get("PGDATABASE") else None
            result = backup_full_system(Path("var"), args.destination, db_conn_factory=factory)
        elif args.command == "restore-system":
            from .backup import verify_and_restore_backup
            from . import catalog
            import os
            factory = catalog.database if (args.restore_db and os.environ.get("PGDATABASE")) else None
            result = verify_and_restore_backup(args.backup, args.backup_sha256, args.destination, db_conn_factory=factory)
        elif args.command == "telegram-setup":
            from .telegram import discover_telegram_ids
            result = discover_telegram_ids(timeout_seconds=args.timeout)
        elif args.command == "telegram-test":
            from .telegram import send_connectivity_test
            result = send_connectivity_test()
        elif args.command == "run-session":
            import tempfile
            from .history import IST
            from .indicators import parse_bars
            from .runtime import TradingRuntime

            if args.live:
                if args.day:
                    raise ValueError("Live and archived replay are mutually exclusive")
                from .dashboard import serve_dashboard
                result = serve_dashboard(mode=args.mode, open_browser=False, archive_root=args.archive,
                                         ticks=args.ticks, interval_seconds=args.interval_seconds)
            else:
                # Historical analysis must never modify the authoritative account checkpoint.
                with tempfile.TemporaryDirectory() as tmp:
                    rt = TradingRuntime(mode="shadow", var_root=Path(tmp), use_db=False)
                    if args.day is None:
                        result = rt.run_pre_market()
                    else:
                        from datetime import time as dt_time
                        rep = replay_index_prices(args.archive, args.day, datetime.combine(args.day, dt_time(15, 30), IST), 1)
                        n_map = {b.available_at_utc: b for b in parse_bars(rep["events"], SYMBOLS["NIFTY"])}
                        b_map = {b.available_at_utc: b for b in parse_bars(rep["events"], SYMBOLS["BANKNIFTY"])}
                        for ts in sorted(n_map.keys() & b_map.keys()):
                            rt.step_market_tick(at=ts, nifty_bar=n_map[ts], banknifty_bar=b_map[ts])
                        result = rt.run_post_market(at=datetime.combine(args.day, dt_time(15, 31), IST), create_backup=False)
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

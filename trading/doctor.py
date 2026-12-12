"""Diagnostic utility (`python -m trading doctor`) for Windows deployment health."""

from __future__ import annotations

import importlib
import os
import platform
import sys
from pathlib import Path

from .archive import coverage
from .backup import disk_health
from .live_data import FyersLiveClient, check_connectivity
from .megabull import HOST as MEGABULL_HOST
from .policy import APPROVED_POLICY
from .telegram import TelegramConfig


REQUIRED_MODULES = ("duckdb", "pyarrow", "psycopg", "fyers_apiv3", "requests")


def run_diagnostics(
    *,
    archive_root: Path = Path("var/history"),
    var_root: Path = Path("var"),
    check_db: bool = True,
) -> dict:
    """Verify environment, dependencies, disk space, archives, PostgreSQL, and credentials."""
    checks: dict[str, dict] = {}

    checks["python"] = {
        "ok": sys.version_info >= (3, 12),
        "version": platform.python_version(),
        "executable": sys.executable,
    }

    mods = {}
    all_mods_ok = True
    for name in REQUIRED_MODULES:
        try:
            mod = importlib.import_module(name)
            mods[name] = getattr(mod, "__version__", "installed")
        except Exception as exc:
            mods[name] = f"MISSING ({exc})"
            all_mods_ok = False
    checks["dependencies"] = {"ok": all_mods_ok, "packages": mods}

    disk = disk_health(var_root)
    checks["disk"] = {"ok": disk["healthy"], **disk}

    try:
        audit = coverage(archive_root)
        complete_sessions = sum(1 for s in audit["sessions"] if s["minute_check"]["status"] == "complete")
        checks["archive"] = {
            "ok": not audit["archive_issues"],
            "issues": audit["archive_issues"],
            "complete_index_series": complete_sessions,
        }
    except Exception as exc:
        checks["archive"] = {"ok": False, "error": str(exc)}

    db_info = {"ok": False, "configured": bool(os.environ.get("PGDATABASE")), "schema_present": False, "migration_version": None}
    if check_db and db_info["configured"]:
        try:
            from .catalog import database
            with database() as conn:
                exists, = conn.execute("SELECT pg_catalog.to_regnamespace('trading_audit') IS NOT NULL").fetchone()
                db_info["schema_present"] = bool(exists)
                if exists:
                    ver, = conn.execute("SELECT max(version) FROM trading_audit.migration").fetchone()
                    db_info["migration_version"] = ver
                db_info["ok"] = True
        except Exception as exc:
            db_info["error"] = str(exc)
    elif not check_db:
        db_info["ok"] = True
        db_info["skipped"] = True
    checks["postgres"] = db_info

    fyers = FyersLiveClient()
    mb_configured = bool(os.environ.get("MEGABULL_API_KEY"))
    tg_cfg = TelegramConfig.from_env()
    checks["credentials"] = {
        "ok": True,
        "fyers_env_present": fyers.has_credentials,
        "megabull_env_present": mb_configured,
        "megabull_host": MEGABULL_HOST,
    }
    checks["telegram"] = {
        "ok": (not tg_cfg.enabled) or tg_cfg.valid,
        **tg_cfg.safe_summary(),
    }

    checks["policy"] = {
        "ok": APPROVED_POLICY.starting_capital_inr == 50000 and not APPROVED_POLICY.overnight_permitted,
        "starting_capital_inr": APPROVED_POLICY.starting_capital_inr,
        "planned_trade_risk_inr": APPROVED_POLICY.planned_trade_risk_inr,
        "daily_loss_limit_inr": APPROVED_POLICY.daily_loss_limit_inr,
        "baseline_drawdown_limit_inr": APPROVED_POLICY.baseline_drawdown_limit_inr,
    }

    overall_ok = all(
        checks[k]["ok"] for k in ("python", "dependencies", "disk", "archive", "policy")
    )
    return {
        "healthy": overall_ok,
        "checks": checks,
    }

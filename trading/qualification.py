
"""Development-only strategy qualification assessment."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from psycopg.types.json import Jsonb

from .archive import json_digest
from .catalog import _schema, database, read_strategy_experiment
from .history import IST, SYMBOLS
from .index_experiment import experiment_plan


def _forecast_summary(folds, mode):
    """Summarize forecast comparisons without fitting or tuning."""
    comparisons = 0
    wins = 0
    rows = 0

    for fold in folds:
        if not isinstance(fold, dict) or not isinstance(fold.get("symbols"), dict) or not fold["symbols"]:
            raise ValueError("Expected per-index fold scores")
        for scores in fold["symbols"].values():
            score = scores.get(mode) if isinstance(scores, dict) else None
            if not isinstance(score, dict):
                raise ValueError("Missing forecast score for sampling rule")
            count = score.get("scored_rows")

            if type(count) is not int or count <= 0:
                raise ValueError("Invalid evaluation row count")

            try:
                errors = [score[k] for k in ("feature_mae", "prior_mean_mae", "zero_mae")]
                if any(isinstance(v, bool) for v in errors):
                    raise ValueError("Boolean forecast error")
                candidate, prior, zero = (
                    Decimal(v) for v in errors
                )
            except (InvalidOperation, TypeError, ValueError, KeyError) as exc:
                raise ValueError("Invalid forecast error") from exc

            if any(
                not value.is_finite() or value < 0
                for value in (candidate, prior, zero)
            ):
                raise ValueError("Invalid forecast error")

            comparisons += 1
            rows += count
            wins += int(candidate < prior and candidate < zero)

    return dict(
        comparisons=comparisons,
        evaluated_rows=rows,
        beats_both_references=wins,
    )


def _walk_forward(report):
    """Check the recorded expanding-session folds against their previously registered plan."""
    plan = experiment_plan()
    if report.get("specification_sha256") != plan["specification_sha256"]:
        return dict(status="INSUFFICIENT DATA", reason="No matching registered chronology for this assessment")
    spec = plan["specification"]
    days = sorted(spec["sessions"])
    if (report.get("specification") != spec or report.get("research_rows_sha256") != spec["research_rows_sha256"]
            or len(report["folds"]) != len(plan["folds"])):
        raise ValueError("Experiment inputs or fold count disagree with the registered plan")
    modes = (("all_rows", "reference_folds", "eligible_outcomes"),
             ("non_overlapping", "non_overlapping_reference_folds", "selected_outcomes"))
    try:
        for mode, field, count_field in modes:
            refs = report[field]
            if (len(refs) != len(days) or json_digest(refs) != report[field + "_sha256"]
                    or any(ref["session"] != d or ref["replay_id"] != spec["sessions"][d]
                           for ref, d in zip(refs, days, strict=True))):
                raise ValueError("Reference folds disagree with the registered sessions")
            for i, (split, fold, ref) in enumerate(zip(plan["folds"], report["folds"], refs[1:], strict=True), 1):
                if (fold["training"] != split["training"] or fold["evaluation"] != split["evaluation"]
                        or fold["replay_id"] != ref["replay_id"] or set(fold["symbols"]) != set(SYMBOLS.values())
                        or ref["symbols"].keys() != fold["symbols"].keys()):
                    raise ValueError("Walk-forward fold disagrees with the registered split")
                for symbol, result in fold["symbols"].items():
                    training_end = datetime.fromisoformat(result["training_through_utc"])
                    baseline = ref["symbols"][symbol]
                    if (training_end.utcoffset() is None or training_end.astimezone(IST).date().isoformat() != split["training"][-1]
                            or result["training_through_utc"] != baseline["training_through_utc"]
                            or result["training_rows"] != baseline["training_rows"]
                            or result["training_rows"] != sum(r["symbols"][symbol]["eligible_outcomes"] for r in refs[:i])):
                        raise ValueError("Walk-forward training does not match the prior-session reference")
                    score = result[mode]
                    if (score["scored_rows"] != baseline[count_field] or score["zero_mae"] != baseline["zero_forecast_mae"]
                            or score["prior_mean_mae"] != baseline["mean_forecast_mae"]):
                        raise ValueError("Reported scores disagree with the reference evaluation")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Incomplete walk-forward evidence") from exc
    return dict(status="DEVELOPMENT ONLY", verified_folds=len(plan["folds"]), evaluation_sessions=days[1:],
                reason="Recorded splits and training cutoffs match inspected development sessions")


def assess_qualification(report):
    """Assess available development evidence without enabling entries."""
    if (
        not isinstance(report, dict)
        or not isinstance(report.get("experiment"), str)
        or not report["experiment"].strip()
        or report.get("evidence") != "DEVELOPMENT ONLY"
        or report.get("decision") != "NO TRADE"
        or report.get("entries_enabled") is not False
    ):
        raise ValueError("Expected a development-only experiment")

    folds = report.get("folds")

    if not isinstance(folds, list) or not folds:
        raise ValueError("No completed experiment folds")

    if json_digest(folds) != report.get("folds_sha256"):
        raise ValueError("Experiment folds digest mismatch")

    primary = _forecast_summary(folds, "all_rows")
    sensitivity = _forecast_summary(folds, "non_overlapping")

    checks = {
        "forecast_comparison": {
            "status": "DESCRIPTIVE ONLY",
            "all_rows": primary,
            "non_overlapping": sensitivity,
        },
        "data_quality": {
            "status": "INSUFFICIENT DATA",
            "reason": "Index research does not verify executable option data",
        },
        "strategy_backtest": {
            "status": "INSUFFICIENT DATA",
            "reason": "No executable option trade backtest",
        },
        "statistical_validation": {
            "status": "INSUFFICIENT DATA",
            "reason": "Independent statistical qualification not established",
        },
        "walk_forward": _walk_forward(report),
        "independent_holdout": {
            "status": "INSUFFICIENT DATA",
            "reason": "No untouched holdout evaluation",
        },
        "execution_feasibility": {
            "status": "INSUFFICIENT DATA",
            "reason": "Executable prices, costs and slippage unverified",
        },
        "risk_compatibility": {
            "status": "INSUFFICIENT DATA",
            "reason": "No verified strategy-specific execution risk",
        },
        "forward_paper_validation": {
            "status": "INSUFFICIENT DATA",
            "reason": "No verified forward paper-trading evidence",
        },
    }

    assessment = dict(
        format_version=2,
        candidate=report["experiment"],
        experiment_sha256=json_digest(report),
        qualification="candidate",
        stage_a_eligible=False,
        stage_b_qualified=False,
        checks=checks,
        evidence="DEVELOPMENT ONLY",
        decision="NO TRADE",
        entries_enabled=False,
    )

    return dict(
        assessment,
        qualification_sha256=json_digest(assessment),
    )

def assess_registered_experiment(experiment_sha256, *, record=False):
    """Assess a verified experiment and optionally retain its versioned gate evidence."""
    report = read_strategy_experiment(experiment_sha256)
    result = assess_qualification(report)
    if record:
        payload = dict(result)
        key = payload.pop("qualification_sha256")
        with database() as conn:
            _schema(conn, install=True, qualifications=True)
            source = conn.execute("""SELECT report FROM trading_audit.strategy_experiment
                                     WHERE experiment_sha256=%s FOR SHARE""", (experiment_sha256,)).fetchone()
            if source != (report,):
                raise ValueError("Experiment changed before recording qualification")
            conn.execute("""INSERT INTO trading_audit.qualification_assessment
                            (qualification_sha256, experiment_sha256, assessment) VALUES (%s,%s,%s)
                            ON CONFLICT (qualification_sha256) DO NOTHING""", (key, experiment_sha256, Jsonb(payload)))
            stored = conn.execute("""SELECT experiment_sha256, assessment FROM trading_audit.qualification_assessment
                                     WHERE qualification_sha256=%s""", (key,)).fetchone()
            if stored != (experiment_sha256, payload):
                raise ValueError("Stored qualification differs from computed assessment")
    return result


def qualification_history(experiment_sha256):
    """Read the recorded assessments, including reports from older assessment versions."""
    read_strategy_experiment(experiment_sha256)
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _schema(conn, install=False)
        installed, = conn.execute("SELECT EXISTS(SELECT 1 FROM trading_audit.migration WHERE version=5)").fetchone()
        history = []
        if installed:
            rows = conn.execute("""SELECT qualification_sha256, assessment, recorded_at
                                   FROM trading_audit.qualification_assessment WHERE experiment_sha256=%s
                                   ORDER BY recorded_at, qualification_sha256""", (experiment_sha256,))
            for key, assessment, recorded in rows:
                if json_digest(assessment) != key or assessment.get("experiment_sha256") != experiment_sha256:
                    raise ValueError("Stored qualification history digest mismatch")
                history.append(dict(qualification_sha256=key, recorded_at=recorded.isoformat(), assessment=assessment))
    return dict(experiment_sha256=experiment_sha256, assessments=history, decision="NO TRADE", entries_enabled=False)

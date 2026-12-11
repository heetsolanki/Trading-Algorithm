"""Predeclare final evaluation metadata and consume a frozen cohort once, before reading observations."""

import re
from datetime import date

from psycopg.types.json import Jsonb

from .archive import digest, json_digest
from .catalog import _schema, _validate_strategy_experiment, database
from .index_experiment import experiment_plan


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Expected a lowercase SHA-256 identifier")
    return value


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected an ISO session date")
    return date.fromisoformat(value)


def _validate(manifest):
    fields = {"format_version", "first_session", "last_session", "dataset_sha256", "experiments", "protocol"}
    if (not isinstance(manifest, dict) or set(manifest) != fields or type(manifest["format_version"]) is not int
            or manifest["format_version"] != 1):
        raise ValueError("Unknown holdout manifest format")
    first, last = _day(manifest["first_session"]), _day(manifest["last_session"])
    if last < first:
        raise ValueError("Holdout end precedes its start")
    _digest(manifest["dataset_sha256"])
    cohort = manifest["experiments"]
    if not isinstance(cohort, list) or not cohort:
        raise ValueError("Expected registered experiment IDs")
    if len({_digest(key) for key in cohort}) != len(cohort):
        raise ValueError("Duplicate experiment in holdout cohort")
    protocol = manifest["protocol"]
    if (not isinstance(protocol, dict) or set(protocol) != {"metric", "reference", "acceptance_rule"}
            or not all(isinstance(v, str) and v.strip() for v in protocol.values())):
        raise ValueError("Predeclare the metric, reference and acceptance rule")
    return first, last


def _candidate_versions(conn, key, experiments):
    rows = conn.execute("""SELECT c.experiment_sha256, c.specification_sha256, e.report
                           FROM trading_audit.holdout_candidate c JOIN trading_audit.strategy_experiment e
                           USING (experiment_sha256) WHERE c.plan_sha256=%s ORDER BY c.experiment_sha256""", (key,)).fetchall()
    versions = {experiment: version for experiment, version, source in rows
                if source.get("specification_sha256") == version and json_digest(source) == experiment}
    if sorted(versions) != experiments or len(rows) != len(versions):
        raise ValueError("Stored holdout candidate versions disagree with its frozen cohort")
    return versions


def declare_holdout(manifest):
    first, last = _validate(manifest)
    manifest = dict(manifest, experiments=sorted(manifest["experiments"]))
    key = json_digest(manifest)
    known = experiment_plan()["specification"]
    if first <= max(map(_day, known["sessions"])):
        raise ValueError("Final holdout must follow inspected development sessions")
    if manifest["dataset_sha256"] in {known["research_rows_sha256"], known["archive_inventory_sha256"],
                                      *known["sessions"].values(), *known["archive_receipts"]}:
        raise ValueError("Holdout uses development data")
    with database() as conn:
        _schema(conn, install=True, holdouts=True)
        existing = conn.execute("SELECT manifest FROM trading_audit.holdout_plan WHERE plan_sha256=%s", (key,)).fetchone()
        if existing:
            if existing != (manifest,):
                raise ValueError("Stored holdout manifest digest mismatch")
            _candidate_versions(conn, key, manifest["experiments"])
            return key
        if conn.execute("""SELECT 1 FROM trading_audit.index_capture WHERE session_date BETWEEN %s AND %s
                           LIMIT 1""", (first, last)).fetchone():
            raise ValueError("Holdout overlaps cataloged development captures")
        if conn.execute("""SELECT 1 FROM trading_audit.strategy_experiment e,
                           jsonb_object_keys(e.report->'specification'->'sessions') d
                           WHERE d::date BETWEEN %s AND %s LIMIT 1""", (first, last)).fetchone():
            raise ValueError("Holdout overlaps a registered development experiment")
        version, = conn.execute("SELECT max(version) FROM trading_audit.migration").fetchone()
        if version >= 7 and conn.execute("""SELECT 1 FROM trading_audit.experiment_attempt a,
                            jsonb_object_keys(a.specification->'sessions') d
                            WHERE d::date BETWEEN %s AND %s LIMIT 1""", (first, last)).fetchone():
            raise ValueError("Holdout overlaps a recorded development attempt")
        if conn.execute("""SELECT 1 FROM trading_audit.holdout_plan WHERE dataset_sha256=%s OR
                           (first_session <= %s AND last_session >= %s) LIMIT 1""",
                        (manifest["dataset_sha256"], last, first)).fetchone():
            raise ValueError("Final holdout dates or dataset already reserved")
        versions = {}
        for experiment in manifest["experiments"]:
            row = conn.execute("""SELECT report FROM trading_audit.strategy_experiment
                                  WHERE experiment_sha256=%s FOR SHARE""", (experiment,)).fetchone()
            if not row or json_digest(row[0]) != experiment:
                raise ValueError("Missing or changed registered experiment")
            report = row[0]
            _validate_strategy_experiment(report)
            spec = report["specification"]
            sessions = spec.get("sessions")
            if not isinstance(sessions, dict) or not sessions or first <= max(map(_day, sessions)):
                raise ValueError("Holdout must follow the candidate's dated development evidence")
            development_ids = {report["research_rows_sha256"], spec.get("archive_inventory_sha256"),
                               *sessions.values(), *spec.get("archive_receipts", [])}
            if manifest["dataset_sha256"] in development_ids:
                raise ValueError("Holdout uses development data")
            version = report["specification_sha256"]
            if version in versions or conn.execute("""SELECT 1 FROM trading_audit.holdout_candidate
                                                      WHERE specification_sha256=%s""", (version,)).fetchone():
                raise ValueError("Candidate version already has a final holdout")
            versions[version] = experiment
        conn.execute("""INSERT INTO trading_audit.holdout_plan
                        (plan_sha256,manifest,first_session,last_session,dataset_sha256) VALUES (%s,%s,%s,%s,%s)""",
                     (key, Jsonb(manifest), first, last, manifest["dataset_sha256"]))
        for version, experiment in versions.items():
            conn.execute("INSERT INTO trading_audit.holdout_candidate VALUES (%s,%s,%s)", (version, experiment, key))
    return key


def holdout_status():
    """List metadata only, also on pre-holdout catalogs."""
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _schema(conn, install=False)
        installed, = conn.execute("SELECT EXISTS(SELECT 1 FROM trading_audit.migration WHERE version=6)").fetchone()
        plans = []
        if installed:
            for key, manifest, declared, started, finished, outcome, digest, result in conn.execute("""
                    SELECT plan_sha256, manifest, declared_at, started_at, finished_at, outcome, result_sha256, result
                    FROM trading_audit.holdout_plan ORDER BY declared_at, plan_sha256"""):
                if json_digest(manifest) != key:
                    raise ValueError("Stored holdout manifest digest mismatch")
                if outcome == "completed" and json_digest(result) != digest:
                    raise ValueError("Stored holdout result digest mismatch")
                versions = _candidate_versions(conn, key, manifest["experiments"])
                plans.append(dict(plan_sha256=key, manifest=manifest, candidate_versions=versions, declared_at=declared.isoformat(),
                                  started_at=started.isoformat() if started else None,
                                  finished_at=finished.isoformat() if finished else None,
                                  state=outcome or ("started" if started else "declared"), result_sha256=digest))
    return dict(plans=plans, decision="NO TRADE", entries_enabled=False)


def evaluate_holdout_once(plan_sha256, load_dataset, evaluate):
    """Commit access before loading sealed bytes. Pass only digest-verified input to the evaluator."""
    key = _digest(plan_sha256)
    with database() as conn:
        _schema(conn, install=False)
        row = conn.execute("""UPDATE trading_audit.holdout_plan SET started_at=clock_timestamp()
                              WHERE plan_sha256=%s AND started_at IS NULL RETURNING manifest""", (key,)).fetchone()
        if not row or json_digest(row[0]) != key:
            raise ValueError("Holdout plan missing, changed or already used")
        manifest = row[0]
        _candidate_versions(conn, key, manifest["experiments"])
    try:
        sealed = load_dataset(manifest["dataset_sha256"])
        if type(sealed) is not bytes or digest(sealed) != manifest["dataset_sha256"]:
            raise ValueError("Sealed holdout dataset digest mismatch")
        evaluations = evaluate(manifest, sealed)
        if (json_digest(manifest) != key or not isinstance(evaluations, dict)
                or set(evaluations) != set(manifest["experiments"])
                or any(not isinstance(outcome, dict) or not outcome for outcome in evaluations.values())):
            raise ValueError("Holdout result must cover every candidate in the frozen plan")
        result = dict(plan_sha256=key, dataset_sha256=manifest["dataset_sha256"], evaluations=evaluations)
        result_key = json_digest(result)
    except Exception:
        with database() as conn:
            conn.execute("""UPDATE trading_audit.holdout_plan SET outcome='failed', finished_at=clock_timestamp()
                            WHERE plan_sha256=%s""", (key,))
        raise
    with database() as conn:
        conn.execute("""UPDATE trading_audit.holdout_plan SET outcome='completed', finished_at=clock_timestamp(),
                        result_sha256=%s, result=%s WHERE plan_sha256=%s""", (result_key, Jsonb(result), key))
    return result

"""Transactional PostgreSQL receipts for verified offline index replays."""

import os
import re
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from .archive import _read_capture, digest, json_digest, scan_index_captures
from .calendar import load_calendar
from .history import SYMBOLS
from .replay import replay_index_prices


MIGRATION = Path(__file__).with_name("migrations") / "001_index_catalog.sql"
DECISION_MIGRATION = MIGRATION.with_name("002_offline_decision.sql")
PORTFOLIO_MIGRATION = MIGRATION.with_name("003_portfolio_risk.sql")
EXPERIMENT_MIGRATION = MIGRATION.with_name("004_strategy_experiments.sql")
QUALIFICATION_MIGRATION = MIGRATION.with_name("005_qualification_assessments.sql")
HOLDOUT_MIGRATION = MIGRATION.with_name("006_holdout_plans.sql")
ATTEMPT_MIGRATION = MIGRATION.with_name("007_experiment_attempts.sql")
AUTONOMOUS_MIGRATION = MIGRATION.with_name("008_autonomous_platform.sql")
PROVENANCE_MIGRATION = MIGRATION.with_name("009_paper_provenance.sql")
INDEX_ORDER = (SYMBOLS["NIFTY"], SYMBOLS["BANKNIFTY"])


@contextmanager
def database():
    name = os.environ.get("PGDATABASE", "")
    if not re.fullmatch(r"[a-zA-Z0-9_]+", name):
        raise ValueError("Set PGDATABASE to the local audit database name")
    try:
        with psycopg.connect(dbname=name, host="127.0.0.1", hostaddr="127.0.0.1",
                             connect_timeout=5, application_name="trading-index-catalog") as conn:
            yield conn
    except psycopg.Error as exc:
        # Provider diagnostics can include role names, connection parameters or SQL values.
        raise ValueError(f"Local PostgreSQL catalog operation failed (SQLSTATE {exc.sqlstate or 'unavailable'})") from None



def _schema(conn, *, install, decisions=False, portfolio=False, experiments=False, qualifications=False, holdouts=False,
            attempts=False, autonomous=False):
    scripts = [
        p.read_text(encoding="utf-8")
        for p in (
            MIGRATION,
            DECISION_MIGRATION,
            PORTFOLIO_MIGRATION,
            EXPERIMENT_MIGRATION,
            QUALIFICATION_MIGRATION,
            HOLDOUT_MIGRATION,
            ATTEMPT_MIGRATION,
            AUTONOMOUS_MIGRATION,
            PROVENANCE_MIGRATION,
        )
    ]
    expected = [
        (i, digest(sql.encode()))
        for i, sql in enumerate(scripts, start=1)
    ]

    if install:
        conn.execute("SELECT pg_catalog.pg_advisory_xact_lock(42613, 1)")

    exists, = conn.execute(
        "SELECT pg_catalog.to_regnamespace('trading_audit') IS NOT NULL"
    ).fetchone()

    if not exists:
        if not install:
            raise ValueError("No PostgreSQL audit catalog has been initialized")
        conn.execute("CREATE SCHEMA trading_audit")
        conn.execute(
            "CREATE TABLE trading_audit.migration "
            "(version integer PRIMARY KEY, sha256 text NOT NULL)"
        )

    versions = conn.execute(
        "SELECT version, sha256 FROM trading_audit.migration ORDER BY version"
    ).fetchall()

    if (exists and not versions) or versions != expected[:len(versions)]:
        raise ValueError(
            "PostgreSQL audit catalog migration version or checksum mismatch"
        )

    if install:
        if autonomous:
            target = 9
        elif attempts:
            target = 7
        elif holdouts:
            target = 6
        elif qualifications:
            target = 5
        elif experiments:
            target = 4
        elif portfolio or not exists:
            target = 3
        elif decisions:
            target = 2
        else:
            target = len(versions)

        for version, checksum in expected[len(versions):target]:
            conn.execute(scripts[version - 1])
            conn.execute(
                "INSERT INTO trading_audit.migration VALUES (%s, %s)",
                (version, checksum),
            )

    return not exists



def record_offline_decision(report):
    payload = dict(report)
    key = payload.pop("decision_sha256")
    if json_digest(payload) != key:
        raise ValueError("Offline decision digest mismatch")
    replay_id = payload["sessions"][-1]["replay_id"]
    with database() as conn:
        _schema(conn, install=True, decisions=True)
        conn.execute("""INSERT INTO trading_audit.offline_decision (decision_sha256, replay_id, report)
                        VALUES (%s, %s, %s) ON CONFLICT (decision_sha256) DO NOTHING""",
                     (key, replay_id, Jsonb(payload)))
        stored = conn.execute("SELECT replay_id, report FROM trading_audit.offline_decision WHERE decision_sha256=%s",
                              (key,)).fetchone()
        if stored != (replay_id, payload):
            raise ValueError("Stored offline decision disagrees with replay")


def _validate_strategy_experiment(payload):
    if (
        payload.get("decision") != "NO TRADE"
        or payload.get("entries_enabled") is not False
        or payload.get("evidence") != "DEVELOPMENT ONLY"
    ):
        raise ValueError("Experiment must remain development only")

    if not payload.get("folds"):
        raise ValueError("Experiment contains no completed folds")


    digest_fields = (
        ("specification", "specification_sha256"),
        ("reference_folds", "reference_folds_sha256"),
        (
            "non_overlapping_reference_folds",
            "non_overlapping_reference_folds_sha256",
        ),
        ("folds", "folds_sha256"),
    )

    for field, digest_field in digest_fields:
        if field not in payload:
            raise ValueError(f"Missing experiment field: {field}")

        if json_digest(payload[field]) != payload.get(digest_field):
            raise ValueError(f"Experiment digest mismatch: {field}")

    if (
        not isinstance(payload["specification"], dict)
        or payload["specification"].get("experiment")
        != payload.get("experiment")
    ):
        raise ValueError("Experiment specification identity mismatch")

    research_digest = payload.get("research_rows_sha256")

    if (
        not isinstance(research_digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", research_digest)
        or research_digest
        != payload["specification"].get("research_rows_sha256")
    ):
        raise ValueError("Experiment research rows digest mismatch")


def _exclude_holdout_dates(conn, days):
    if not days:
        return
    installed, = conn.execute("SELECT EXISTS(SELECT 1 FROM trading_audit.migration WHERE version=6)").fetchone()
    if installed and conn.execute("""SELECT 1 FROM trading_audit.holdout_plan p, unnest(%s::date[]) d
                                    WHERE d BETWEEN p.first_session AND p.last_session LIMIT 1""", (list(days),)).fetchone():
        raise ValueError("Development date belongs to a declared final holdout")


def start_experiment_attempt(specification):
    with database() as conn:
        _schema(conn, install=True, attempts=True)
        _exclude_holdout_dates(conn, specification["sessions"])
        attempt, = conn.execute("""INSERT INTO trading_audit.experiment_attempt (specification_sha256,specification)
                                   VALUES (%s,%s) RETURNING attempt_id""",
                                (json_digest(specification), Jsonb(specification))).fetchone()
    return attempt


def fail_experiment_attempt(attempt, phase):
    with database() as conn:
        conn.execute("""UPDATE trading_audit.experiment_attempt SET outcome='failed', failure_phase=%s,
                        finished_at=clock_timestamp() WHERE attempt_id=%s AND outcome IS NULL""", (phase, attempt))


def record_strategy_experiment(report, *, attempt_id=None):
    """Persist a completed development experiment idempotently."""
    payload = dict(report)
    _validate_strategy_experiment(payload)
    key = json_digest(payload)

    with database() as conn:
        _schema(conn, install=True, experiments=True)
        _exclude_holdout_dates(conn, payload["specification"].get("sessions", {}))

        cursor = conn.execute(
            """INSERT INTO trading_audit.strategy_experiment
               (experiment_sha256, report)
               VALUES (%s, %s)
               ON CONFLICT (experiment_sha256) DO NOTHING""",
            (key, Jsonb(payload)),
        )

        created = cursor.rowcount == 1

        stored = conn.execute(
            """SELECT report
               FROM trading_audit.strategy_experiment
               WHERE experiment_sha256 = %s""",
            (key,),
        ).fetchone()

        if stored != (payload,):
            raise ValueError(
                "Stored experiment disagrees with the supplied report"
            )
        if attempt_id is not None:
            updated = conn.execute("""UPDATE trading_audit.experiment_attempt SET outcome='completed',
                                      finished_at=clock_timestamp(), experiment_sha256=%s WHERE attempt_id=%s
                                      AND specification_sha256=%s AND specification=%s AND outcome IS NULL""",
                                   (key, attempt_id, payload["specification_sha256"], Jsonb(payload["specification"])))
            if updated.rowcount != 1:
                raise ValueError("Experiment result differs from the open recorded attempt")

    return dict(
        experiment_sha256=key,
        created=created,
        decision="NO TRADE",
        entries_enabled=False,
    )


def _research_inventory(specifications, reports, attempts):
    """Count recorded specifications independently of retries and repeated result digests."""
    results = defaultdict(list)
    states = {key: dict(started=0, failed=0, completed=0) for key in specifications}
    completions = defaultdict(list)
    for report, key in reports.items():
        results[key].append(report)
    for attempt in attempts:
        key = attempt["specification_sha256"]
        states[key][attempt["state"]] += 1
        if attempt["state"] == "completed":
            completions[key].append(attempt["experiment_sha256"])

    by_rows = defaultdict(list)
    shared_replays = defaultdict(list)
    for key, spec in sorted(specifications.items()):
        rows_key = spec.get("research_rows_sha256")
        if not isinstance(rows_key, str) or not re.fullmatch(r"[0-9a-f]{64}", rows_key):
            rows_key = None
        by_rows[rows_key].append(dict(candidate=spec["experiment"], specification_sha256=key,
                                      recorded_attempts=states[key], report_digests=sorted(results[key]),
                                      repeated_completions=len(completions[key]) - len(set(completions[key]))))
        sessions = spec.get("sessions")
        if not isinstance(sessions, dict):
            continue
        for day, replay in sessions.items():
            if isinstance(replay, str) and re.fullmatch(r"[0-9a-f]{64}", replay):
                shared_replays[day, replay].append(key)

    return dict(by_research_rows=[dict(research_rows_sha256=key, distinct_specifications=len(variants), versions=variants)
                                  for key, variants in sorted(by_rows.items(), key=lambda item: item[0] or "")],
                shared_session_replays=[dict(session=day, replay_id=pin, specifications=keys)
                                        for (day, pin), keys in sorted(shared_replays.items()) if len(keys) > 1])


def experiment_attempt_history():
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _schema(conn, install=False)
        version, = conn.execute("SELECT max(version) FROM trading_audit.migration").fetchone()
        reports, specifications = {}, {}
        if version >= 4:
            for key, report in conn.execute("SELECT experiment_sha256,report FROM trading_audit.strategy_experiment"):
                if json_digest(report) != key:
                    raise ValueError("Stored experiment digest mismatch")
                _validate_strategy_experiment(report)
                spec_key = report["specification_sha256"]
                specifications[spec_key] = report["specification"]
                reports[key] = spec_key
        unlinked = set(reports)
        attempts = []
        if version >= 7:
            for attempt, spec_key, spec, started, finished, outcome, phase, report in conn.execute("""
                    SELECT attempt_id,specification_sha256,specification,started_at,finished_at,outcome,
                           failure_phase,experiment_sha256 FROM trading_audit.experiment_attempt ORDER BY attempt_id"""):
                if json_digest(spec) != spec_key:
                    raise ValueError("Recorded attempt specification digest mismatch")
                if report is not None and reports.get(report) != spec_key:
                    raise ValueError("Completed attempt refers to a different specification")
                specifications[spec_key] = spec
                attempts.append(dict(attempt_id=attempt, candidate=spec["experiment"], specification_sha256=spec_key,
                                     started_at=started.isoformat(), finished_at=finished.isoformat() if finished else None,
                                     state=outcome or "started", failure_phase=phase, experiment_sha256=report))
                unlinked.discard(report)
    return dict(attempts=attempts, reports_without_linked_attempt=sorted(unlinked),
                research_inventory=_research_inventory(specifications, reports, attempts),
                decision="NO TRADE", entries_enabled=False)


def read_strategy_experiment(experiment_sha256):
    """Retrieve and verify a registered development experiment."""

    if (
        not isinstance(experiment_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", experiment_sha256)
    ):
        raise ValueError("Expected a SHA-256 experiment ID")

    with database() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        _schema(conn, install=False)

        exists, = conn.execute(
            """SELECT pg_catalog.to_regclass(
                'trading_audit.strategy_experiment'
            ) IS NOT NULL"""
        ).fetchone()

        if not exists:
            raise ValueError(
                "Strategy experiment registry has not been initialized"
            )

        stored = conn.execute(
            """SELECT report
               FROM trading_audit.strategy_experiment
               WHERE experiment_sha256 = %s""",
            (experiment_sha256,),
        ).fetchone()

        if stored is None:
            raise ValueError(
                "Experiment ID is absent from the PostgreSQL audit catalog"
            )

        report = stored[0]

        if not isinstance(report, dict):
            raise ValueError("Invalid stored experiment report")

        if json_digest(report) != experiment_sha256:
            raise ValueError("Stored experiment digest mismatch")

        _validate_strategy_experiment(report)

    return report


def _record(replay):
    params = {k: v for k, v in replay.items() if k not in ("events", "event_count", "captures")}
    params["replay_format_version"] = 1
    ids = tuple(replay["captures"][s]["capture_id"] for s in INDEX_ORDER)
    replay_id = json_digest(dict(parameters=params, captures=replay["captures"]))
    return replay_id, params, ids, replay["event_count"], json_digest(replay["events"])


def _read(conn, replay_id):
    row = conn.execute("""SELECT parameters, nifty_capture, banknifty_capture, event_count, events_sha256
                          FROM trading_audit.index_replay WHERE replay_id = %s""", (replay_id,)).fetchone()
    if row is None:
        raise ValueError("Replay ID is absent from the PostgreSQL audit catalog")
    return row


def _catalog_capture(conn, capture_id, values, *, insert):
    created = False
    if insert:
        _exclude_holdout_dates(conn, [values[2]])
        cursor = conn.execute("""INSERT INTO trading_audit.index_capture
                                 (capture_id, provider, symbol, session_date, raw_sha256, parquet_sha256)
                                 VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (capture_id) DO NOTHING""",
                              (capture_id, *values))
        created = cursor.rowcount == 1
    stored = conn.execute("""SELECT provider, symbol, session_date, raw_sha256, parquet_sha256
                             FROM trading_audit.index_capture WHERE capture_id = %s""", (capture_id,)).fetchone()
    if stored != values:
        raise ValueError("Catalog capture disagrees with verified archive evidence")
    return created


def _reconcile(conn, replay, *, insert):
    replay_id, params, ids, count, events_hash = _record(replay)
    for symbol, capture in replay["captures"].items():
        values = (replay["source"], symbol, date.fromisoformat(replay["session"]),
                  capture["raw_sha256"], capture["parquet_sha256"])
        _catalog_capture(conn, capture["capture_id"], values, insert=insert)
    if insert:
        conn.execute("""INSERT INTO trading_audit.index_replay
                        (replay_id, parameters, nifty_capture, banknifty_capture, event_count, events_sha256)
                        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (replay_id) DO NOTHING""",
                     (replay_id, Jsonb(params), *ids, count, events_hash))
    if _read(conn, replay_id) != (params, *ids, count, events_hash):
        raise ValueError("Catalog replay disagrees with verified inputs or ordered events")
    return dict(replay_id=replay_id, event_count=count, events_sha256=events_hash,
                captures=replay["captures"], decision=replay["decision"], entries_enabled=False)


def catalog_replay(root, day, cutoff, bar_minutes):
    with database() as conn:
        _schema(conn, install=True)
        _exclude_holdout_dates(conn, [day])
        replay = replay_index_prices(root, day, cutoff, bar_minutes)
        return _reconcile(conn, replay, insert=True)


def register_index_capture(root, capture_id):
    if not re.fullmatch(r"[0-9a-f]{64}", capture_id):
        raise ValueError("Expected a SHA-256 index capture ID")
    version, calendar = load_calendar()
    groups, issues = scan_index_captures(root, calendar)
    if issues:
        raise ValueError("Index archive contains incomplete or corrupt evidence")
    for (symbol, day), captures in groups.items():
        session = dict(captures)
        if capture_id in session:
            break
    else:
        raise ValueError("Index capture ID is absent from the archive")
    meta = session[capture_id]
    if meta["quality"] != "observed" or meta["minute_check"]["status"] != "complete":
        raise ValueError("Index registration requires a complete observed calendar session")
    if any(peer["quality"] != "observed" or peer["observations_sha256"] != meta["observations_sha256"]
           for peer in session.values()):
        raise ValueError("Conflicting index evidence for this symbol and session")
    with database() as conn:
        _schema(conn, install=True)
        peers = conn.execute("""SELECT capture_id, raw_sha256, parquet_sha256 FROM trading_audit.index_capture
                                WHERE provider = %s AND symbol = %s AND session_date = %s""",
                             (meta["source"], symbol, day)).fetchall()
        for key, raw_hash, parquet_hash in peers:
            if key not in session:
                raise ValueError("Registered same-session capture is absent from the verified archive")
            if (raw_hash, parquet_hash) != (session[key]["raw_sha256"], session[key]["parquet_sha256"]):
                raise ValueError("Catalog capture disagrees with verified archive evidence")
        values = (meta["source"], symbol, day, meta["raw_sha256"], meta["parquet_sha256"])
        created = _catalog_capture(conn, capture_id, values, insert=True)
    return dict(capture_id=capture_id, created=created, provider=meta["source"], symbol=symbol,
                session_date=day.isoformat(), rows=meta["rows"], calendar_version=version,
                observations_sha256=meta["observations_sha256"], decision="NO TRADE", entries_enabled=False)


def pinned_replay(root, params, ids, *, inventory_sha256=None):
    try:
        day = date.fromisoformat(params["session"])
        cutoff = datetime.fromisoformat(params["as_of_utc"])
        bar_minutes = params["bar_minutes"]
        calendar_version = params["calendar_version"]
    except (KeyError, ValueError, TypeError):
        raise ValueError("Invalid replay parameters in audit catalog") from None
    return replay_index_prices(root, day, cutoff, bar_minutes, capture_ids=ids, calendar_version=calendar_version,
                               inventory_sha256=inventory_sha256)


def _verified_sessions(root, replay_ids, *, inventory_sha256=None):
    if not replay_ids or any(not re.fullmatch(r"[0-9a-f]{64}", key) for key in replay_ids):
        raise ValueError("Expected a SHA-256 replay ID for each selected session")
    sessions = []
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _schema(conn, install=False)
        for key in replay_ids:
            params, nifty, bank, _, _ = _read(conn, key)
            replay = pinned_replay(root, params, dict(zip(INDEX_ORDER, (nifty, bank))), inventory_sha256=inventory_sha256)
            if _record(replay)[0] != key:
                raise ValueError("Catalog replay ID disagrees with verified inputs")
            receipt = _reconcile(conn, replay, insert=False)
            sessions.append((params, receipt, replay["events"]))
    return sessions


def verified_catalog_record(root, replay_id):
    (params, receipt, _), = _verified_sessions(root, [replay_id])
    return dict(parameters=params, receipt=receipt)


def verify_catalog_replay(root, replay_id):
    return verified_catalog_record(root, replay_id)["receipt"]


def replay_catalog_sessions(root, replay_ids, as_of, *, inventory_sha256=None):
    """Return the visible prefix of explicitly selected, verified catalog replays."""
    if as_of.utcoffset() is None:
        raise ValueError("Replay cutoff must include a UTC offset")
    cutoff = as_of.astimezone(timezone.utc)
    sessions = sorted(_verified_sessions(root, replay_ids, inventory_sha256=inventory_sha256), key=lambda s: s[0]["session"])
    if len({params["session"] for params, _, _ in sessions}) != len(sessions):
        raise ValueError("Choose only one pinned replay per session date")
    if len({params["bar_minutes"] for params, _, _ in sessions}) != 1:
        raise ValueError("Choose pinned replays with the same bar duration")
    slices, events = [], []
    for params, receipt, session_events in sessions:
        visible = [e for e in session_events if datetime.fromisoformat(e["available_at_utc"]) <= cutoff]
        slices.append(dict(session=params["session"], replay_id=receipt["replay_id"],
                           event_count=len(visible), events_sha256=json_digest(visible)))
        events.extend(visible)
    return dict(source="FYERS", decision="NO TRADE", entries_enabled=False, as_of_utc=cutoff.isoformat(),
                availability="modeled candle close", bar_minutes=sessions[0][0]["bar_minutes"],
                sessions=slices, event_count=len(events), events_sha256=json_digest(events), events=events)


def reconcile_index_archive(root):
    with database() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _schema(conn, install=False)
        rows = conn.execute("""SELECT capture_id, provider, symbol, session_date, raw_sha256, parquet_sha256
                               FROM trading_audit.index_capture""").fetchall()
    registered = {key: values for key, *values in rows}
    matched, changed, uncataloged, issues = [], [], [], []
    observations = defaultdict(list)
    try:
        entries = sorted(root.iterdir())
    except FileNotFoundError:
        entries = []
        issues.append(dict(issue="archive root missing"))
    fields = ("provider", "symbol", "session_date", "raw_sha256", "parquet_sha256")
    for path in entries:
        key = path.name
        if not re.fullmatch("[0-9a-f]{64}", key):
            issues.append(dict(issue="incomplete capture" if key.startswith(".pending-") else "unexpected archive entry"))
            continue
        try:
            meta, _ = _read_capture(path)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            problem = dict(capture_id=key, issue="unreadable or corrupt capture")
            (changed if key in registered else issues).append(problem)
            continue
        symbol = meta["request"]["symbol"]
        day = meta["request"]["range_from"]
        if meta["rows"]:
            observations[(symbol, day, meta["observations_sha256"])].append(key)
        if key not in registered:
            uncataloged.append(dict(capture_id=key, provider=meta["source"], symbol=symbol,
                                    session_date=day, quality=meta["quality"], rows=meta["rows"]))
            continue
        values = (meta["source"], symbol, date.fromisoformat(day), meta["raw_sha256"], meta.get("parquet_sha256"))
        different = [f for f, local, db in zip(fields, values, registered[key]) if local != db]
        if different:
            changed.append(dict(capture_id=key, issue="catalog metadata mismatch", fields=different))
        else:
            matched.append(key)
    missing = sorted(registered.keys() - {path.name for path in entries})
    duplicates = [dict(symbol=symbol, session_date=day, observations_sha256=checksum, capture_ids=ids)
                  for (symbol, day, checksum), ids in sorted(observations.items()) if len(ids) > 1]
    return dict(decision="NO TRADE", entries_enabled=False, registered_count=len(registered),
                matched=matched, missing_registered=missing, changed_registered=changed,
                uncataloged=uncataloged, archive_issues=issues, equivalent_receipts=duplicates,
                catalog_matches_archive=not (missing or changed or uncataloged or issues))

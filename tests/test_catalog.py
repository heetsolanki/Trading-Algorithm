import contextlib
import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from trading import catalog
from trading import recovery
from trading.__main__ import main
from trading.archive import save_capture
from trading.history import HistoryRequest, IST, SYMBOLS


class CatalogConfigTests(unittest.TestCase):
    def test_registration_requires_capture_digest(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            catalog.register_index_capture(Path("."), "../history")

    def test_requires_explicit_local_database_name(self):
        for invalid in ("", "host=example.invalid", "postgresql://example.invalid/db"):
            with self.subTest(invalid=invalid), patch.dict(os.environ, PGDATABASE=invalid):
                with self.assertRaisesRegex(ValueError, "Set PGDATABASE"), catalog.database():
                    self.fail("Invalid configuration opened a connection")


@unittest.skipUnless(os.environ.get("TRADING_TEST_POSTGRES") == "1", "requires local PostgreSQL test database")
class PostgresCatalogTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get("PGDATABASE") != "trading_catalog_test":
            self.fail("Set PGDATABASE=trading_catalog_test to run PostgreSQL integration tests")
        # Every case owns a freshly created database. Never clear an existing catalog.
        self.admin = psycopg.connect(dbname="trading_catalog_test", host="127.0.0.1",
                                     hostaddr="127.0.0.1", autocommit=True, connect_timeout=5)
        self.addCleanup(self.admin.close)
        self.enterContext(patch.dict(os.environ, PGDATABASE=self.fresh_database()))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.temp / "history"
        self.day = date(2026, 3, 9)
        self.cutoff = datetime(2026, 3, 9, 9, 20, tzinfo=IST)
        start = int(self.cutoff.replace(minute=15).timestamp())
        rows = [[start + 60*i, 10, 12, 9, 11, 0] for i in range(375)]
        self.raw = json.dumps(dict(s="ok", candles=rows)).encode()
        for name in SYMBOLS:
            self.capture(name)

    def capture(self, name):
        return save_capture(self.root, HistoryRequest(name, self.day), self.raw)

    def fresh_database(self):
        name = "trading_test_" + uuid4().hex
        self.admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.addCleanup(self.admin.execute, sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        return name

    def command(self, *args, expected_code=0):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--archive", str(self.root), *args]), expected_code)
        return json.loads(out.getvalue())

    def test_pinned_sessions_across_weekend(self):
        friday = self.day - timedelta(days=3)
        data = json.loads(self.raw)
        for row in data["candles"]:
            row[0] -= 3 * 86400
        for name in SYMBOLS:
            save_capture(self.root, HistoryRequest(name, friday), json.dumps(data).encode())
        monday_close = self.cutoff.replace(hour=15, minute=30)
        friday_close = monday_close - timedelta(days=3)
        first = catalog.catalog_replay(self.root, friday, friday_close, 1)
        second = catalog.catalog_replay(self.root, self.day, monday_close, 1)
        ids = [second["replay_id"], first["replay_id"]]

        def replay(cutoff):
            return self.command("replay-catalog-sessions", *ids, "--as-of", cutoff.isoformat())

        friday_done = replay(friday_close)
        self.assertEqual(friday_done["events_sha256"], first["events_sha256"])
        self.assertEqual(friday_done["event_count"], 750)
        monday_first_close = self.cutoff.replace(minute=16)
        for cutoff in (friday_close + timedelta(days=1), friday_close + timedelta(days=2),
                       monday_first_close - timedelta(microseconds=1)):
            self.assertEqual(replay(cutoff)["events"], friday_done["events"])
        monday_started = replay(monday_first_close)
        self.assertEqual(monday_started["events"][:750], friday_done["events"])
        self.assertEqual([e["symbol"] for e in monday_started["events"][750:]], sorted(SYMBOLS.values()))
        full = replay(monday_close)
        self.assertEqual([s["events_sha256"] for s in full["sessions"]], [first["events_sha256"], second["events_sha256"]])
        self.assertEqual(full["events"][:752], monday_started["events"])
        keys = [(e["available_at_utc"], e["symbol"]) for e in full["events"]]
        self.assertEqual(len(keys), 1500)
        self.assertEqual(keys, sorted(set(keys)))
        self.assertFalse(full["entries_enabled"])
        five = catalog.catalog_replay(self.root, friday, friday_close, 5)
        with self.assertRaisesRegex(ValueError, "same bar duration"):
            catalog.replay_catalog_sessions(self.root, [five["replay_id"], second["replay_id"]], monday_close)

    def test_pinned_session_limits_and_incompatible_inputs(self):
        short = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        later = self.cutoff + timedelta(minutes=10)
        full = catalog.catalog_replay(self.root, self.day, later, 1)
        with self.assertRaisesRegex(ValueError, "one pinned replay"):
            catalog.replay_catalog_sessions(self.root, [short["replay_id"], full["replay_id"]], later)
        result = catalog.replay_catalog_sessions(self.root, [short["replay_id"]], later)
        self.assertEqual(result["events_sha256"], short["events_sha256"])
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            catalog.replay_catalog_sessions(self.root, [short["replay_id"]], later.replace(tzinfo=None))
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_replay SET events_sha256=%s WHERE replay_id=%s",
                       ("0" * 64, short["replay_id"]))
        with self.assertRaisesRegex(ValueError, "ordered events"):
            catalog.replay_catalog_sessions(self.root, [short["replay_id"]], self.cutoff.replace(hour=8))

    def test_reconciliation_preserves_distinct_receipts_and_reports_directory_loss(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 5)
        captures = original["captures"]
        pinned = captures[SYMBOLS["NIFTY"]]["capture_id"]
        with patch.dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on"):
            audit = self.command("reconcile-index-archive")
            self.assertEqual(audit["matched"], sorted(cap["capture_id"] for cap in captures.values()))
            self.assertEqual(audit["equivalent_receipts"], [])
            self.assertTrue(audit["catalog_matches_archive"])
            copy = save_capture(self.root, HistoryRequest("NIFTY", self.day), self.raw + b"\n")["capture_id"]
            audit = self.command("reconcile-index-archive", expected_code=1)
            self.assertEqual([row["capture_id"] for row in audit["uncataloged"]], [copy])
            self.assertEqual(audit["equivalent_receipts"][0]["capture_ids"], sorted([copy, pinned]))
            self.assertEqual(audit["missing_registered"], [])
            (self.root / pinned).rename(self.temp / "held")
            audit = self.command("reconcile-index-archive", expected_code=1)
            self.assertEqual(audit["missing_registered"], [pinned])
            self.assertEqual(audit["equivalent_receipts"], [])
            self.assertEqual(audit["registered_count"], 2)
            self.assertEqual(audit["uncataloged"][0]["capture_id"], copy)
            self.root.rename(self.temp / "offline")
            audit = self.command("reconcile-index-archive", expected_code=1)
            self.assertEqual(audit["missing_registered"], sorted(cap["capture_id"] for cap in captures.values()))
            self.assertEqual(audit["archive_issues"], [{"issue": "archive root missing"}])

    def test_individual_registration_concurrent_first_import_and_retries(self):
        isolated = self.temp / "nifty_only"
        query = HistoryRequest("NIFTY", self.day)
        keys = [save_capture(isolated, query, raw)["capture_id"] for raw in (self.raw, self.raw + b"\n")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda key: catalog.register_index_capture(isolated, key), keys * 2))
        for key in keys:
            self.assertCountEqual([r["created"] for r in results if r["capture_id"] == key], [True, False])
        self.assertTrue(catalog.reconcile_index_archive(isolated)["catalog_matches_archive"])
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (0,))

    def test_individual_registration_preserves_the_existing_replay(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        key = self.capture("NIFTY")["capture_id"]
        first = self.command("register-index-capture", key)
        self.assertTrue(first["created"])
        self.assertEqual(self.command("register-index-capture", key), {**first, "created": False})
        self.assertEqual(self.command("verify-catalog-replay", original["replay_id"]), original)
        self.assertEqual(self.command("reconcile-index-archive")["registered_count"], 3)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (1,))

    def test_individual_registration_rejects_conflicts_corruption_and_missing_peers(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        pinned = original["captures"][SYMBOLS["NIFTY"]]["capture_id"]
        key = self.capture("NIFTY")["capture_id"]
        query = HistoryRequest("NIFTY", self.day)
        data = json.loads(self.raw)
        data["candles"][0][-1] += 1
        revised = save_capture(self.root, query, json.dumps(data).encode())["capture_id"]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            catalog.register_index_capture(self.root, key)
        (self.root / revised).rename(self.temp / "different")
        (self.root / pinned).rename(self.temp / "held")
        with self.assertRaisesRegex(ValueError, "absent"):
            catalog.register_index_capture(self.root, key)
        (self.temp / "held").rename(self.root / pinned)
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_capture SET raw_sha256=%s WHERE capture_id=%s", ("0"*64, pinned))
        with self.assertRaisesRegex(ValueError, "disagrees"):
            catalog.register_index_capture(self.root, key)
        (self.root / key / "response.bin").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "corrupt"):
            catalog.register_index_capture(self.root, key)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (2,))

    def test_individual_registration_requires_full_observed_calendar_grid(self):
        for i, candles in enumerate(([], json.loads(self.raw)["candles"][1:])):
            root = self.temp / str(i)
            capture = save_capture(root, HistoryRequest("NIFTY", self.day),
                                   json.dumps(dict(s="ok", candles=candles)).encode())
            with self.assertRaisesRegex(ValueError, "complete observed"):
                catalog.register_index_capture(root, capture["capture_id"])
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT to_regnamespace('trading_audit')").fetchone(), (None,))

    def test_reconciliation_distinguishes_bad_bytes_metadata_and_uncataloged_quality(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        nifty, bank = (original["captures"][s]["capture_id"] for s in catalog.INDEX_ORDER)
        (self.root / nifty / "candles.parquet").write_bytes(b"damaged")
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_capture SET symbol=%s, raw_sha256=%s WHERE capture_id=%s",
                       ("wrong", "0" * 64, bank))
        bad = self.capture("NIFTY")["capture_id"]
        (self.root / bad / "request.json").write_bytes(b"damaged")
        empty = save_capture(self.root, HistoryRequest("BANKNIFTY", self.day), b'{"s":"ok","candles":[]}')["capture_id"]
        (self.root / ".pending-interrupted").mkdir()
        audit = self.command("reconcile-index-archive", expected_code=1)
        self.assertEqual(audit["matched"], [])
        self.assertEqual(audit["missing_registered"], [])
        changed = {row["capture_id"]: row for row in audit["changed_registered"]}
        self.assertEqual(changed[nifty]["issue"], "unreadable or corrupt capture")
        self.assertEqual(changed[bank]["fields"], ["symbol", "raw_sha256"])
        self.assertEqual(audit["uncataloged"], [dict(capture_id=empty, provider="FYERS", symbol=SYMBOLS["BANKNIFTY"],
                                                     session_date=self.day.isoformat(), quality="empty", rows=0)])
        self.assertCountEqual(audit["archive_issues"], [dict(issue="incomplete capture"),
                                                       dict(capture_id=bad, issue="unreadable or corrupt capture")])

    def test_import_and_replay_retain_pinned_evidence(self):
        args = ["catalog-index-replay", self.day.isoformat(), "--as-of", self.cutoff.isoformat(), "--bar-minutes", "5"]
        first = self.command(*args)
        self.assertEqual(first["event_count"], 2)
        self.assertEqual(self.command(*args), first)
        self.capture("NIFTY")
        self.assertEqual(self.command("verify-catalog-replay", first["replay_id"]), first)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (1,))
        # Removing the pinned input must fail even with an equivalent receipt on disk.
        pinned = first["captures"][SYMBOLS["NIFTY"]]["capture_id"]
        (self.root / pinned).rename(self.temp / "held")
        with self.assertRaisesRegex(ValueError, "Pinned index capture"):
            catalog.verify_catalog_replay(self.root, first["replay_id"])

    def test_concurrent_first_import_and_event_conflict(self):
        def run():
            return catalog.catalog_replay(self.root, self.day, self.cutoff, 1)

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = [pool.submit(run) for _ in range(2)]
            first, second = (future.result() for future in receipts)
        self.assertEqual(first, second)
        with catalog.database() as db:
            db.execute("UPDATE trading_audit.index_replay SET events_sha256 = %s", ("0"*64,))
        with self.assertRaisesRegex(ValueError, "ordered events"):
            run()
        with self.assertRaisesRegex(ValueError, "ordered events"):
            catalog.verify_catalog_replay(self.root, first["replay_id"])

    def test_recover_only_pinned_inputs_without_source(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 5)
        extra = self.capture("NIFTY")["capture_id"]
        bundle, target = self.temp / "backup", self.temp / "restored"
        backup = self.command("backup-index-replay", original["replay_id"], str(bundle))
        self.assertFalse((bundle / "history" / extra).exists())
        self.root.rename(self.temp / "original_offline")
        with patch.dict(os.environ, PGDATABASE=self.fresh_database()):
            args = ["restore-index-replay", str(bundle), backup["backup_sha256"], str(target)]
            restored = self.command(*args)
            self.assertEqual(self.command(*args), restored)
            bundle.rename(self.temp / "backup_offline")
            self.assertEqual(catalog.verify_catalog_replay(target, original["replay_id"]), original)
            self.assertEqual({k: restored[k] for k in original}, original)
            with catalog.database() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (2,))
                self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (1,))

    def test_damaged_backup_rejected_before_publication(self):
        original = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        bundle, target = self.temp / "backup", self.temp / "restored"
        backup_hash = recovery.backup_replay(self.root, original["replay_id"], bundle)["backup_sha256"]
        folder = next((bundle / "history").iterdir())
        with patch.dict(os.environ, PGDATABASE=self.fresh_database()):
            for filename in recovery.FILES:
                path = folder / filename
                content = path.read_bytes()
                for damage in ("missing", "changed"):
                    with self.subTest(filename=filename, damage=damage):
                        if damage == "missing":
                            path.rename(self.temp / "held")
                        else:
                            path.write_bytes(content + b"changed")
                        with self.assertRaisesRegex(ValueError, "inventory|checksum"):
                            recovery.restore_replay(bundle, backup_hash, target)
                        if damage == "missing":
                            (self.temp / "held").rename(path)
                        else:
                            path.write_bytes(content)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                recovery.restore_replay(bundle, "0" * 64, target)
            self.assertFalse(target.exists())
            target.mkdir()
            sentinel = target / "existing.txt"
            sentinel.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "inventory"):
                recovery.restore_replay(bundle, backup_hash, target)
            self.assertEqual(sentinel.read_bytes(), b"keep")
            with catalog.database() as db:
                self.assertEqual(db.execute("SELECT to_regnamespace('trading_audit')").fetchone(), (None,))

    def test_v1_catalog_upgrade_and_idempotent_offline_decision(self):
        with catalog.database() as db:
            db.execute("CREATE SCHEMA trading_audit")
            db.execute("CREATE TABLE trading_audit.migration (version integer PRIMARY KEY, sha256 text NOT NULL)")
            sql = catalog.MIGRATION.read_text(encoding="utf-8")
            db.execute(sql)
            db.execute("INSERT INTO trading_audit.migration VALUES (1, %s)", (catalog.digest(sql.encode()),))
            catalog._schema(db, install=False)
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.migration").fetchone(), (1,))
        replay = catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.migration").fetchone(), (1,))
        report = dict(decision="NO TRADE", evidence="DEVELOPMENT ONLY", entries_enabled=False,
                      sessions=[dict(replay_id=replay["replay_id"])])
        key = catalog.json_digest(report)
        for _ in range(2):
            catalog.record_offline_decision(dict(report, decision_sha256=key))
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT decision_sha256, report FROM trading_audit.offline_decision").fetchall(),
                             [(key, report)])
        with self.assertRaisesRegex(ValueError, "digest"):
            catalog.record_offline_decision(dict(report, entries_enabled=True, decision_sha256=key))
        report["entries_enabled"] = True
        with self.assertRaisesRegex(ValueError, "23514"):
            catalog.record_offline_decision(dict(report, decision_sha256=catalog.json_digest(report)))

    def test_rollback_and_migration_history_checks(self):
        broken = self.temp / "broken.sql"
        broken.write_text(catalog.MIGRATION.read_text() + "\nSELECT 1/0;", encoding="utf-8")
        with patch.object(catalog, "MIGRATION", broken):
            with self.assertRaisesRegex(ValueError, "22012"), catalog.database() as db:
                catalog._schema(db, install=True)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT to_regnamespace('trading_audit')").fetchone(), (None,))
            catalog._schema(db, install=True)
            db.execute("ALTER TABLE trading_audit.index_replay ADD CHECK (event_count = 0)")
        with self.assertRaisesRegex(ValueError, "23514"):
            catalog.catalog_replay(self.root, self.day, self.cutoff, 1)
        with catalog.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_capture").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM trading_audit.index_replay").fetchone(), (0,))
            db.execute("UPDATE trading_audit.migration SET sha256 = 'changed'")
        with self.assertRaisesRegex(ValueError, "migration version or checksum"):
            catalog.catalog_replay(self.root, self.day, self.cutoff, 1)

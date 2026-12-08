"""Local calendar/serialization fixtures. These tests do not contact a provider."""

import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

from trading.__main__ import main
from trading.archive import coverage, digest, save_capture
from trading.calendar import (CALENDAR_PATH, REVIEWED_SHA256, V1_SHA256, V2_SHA256,
                              assess_minutes, load_calendar, march_fo_expiry_schedule, march_fo_phase)
from trading.history import IST, HistoryRequest


DAY = date(2026, 3, 9)


class CalendarTests(unittest.TestCase):
    def test_fo_session_uses_dated_hours_and_ist(self):
        for timestamp, phase in (("2026-03-09T03:44:59+00:00", "before open"),
                                 ("2026-03-09T03:45:00+00:00", "open"),
                                 ("2026-03-09T15:29:59.999999+05:30", "open"),
                                 ("2026-03-09T10:00:00+00:00", "closed"),
                                 ("2026-03-31T10:00:00+05:30", "non-trading day"),
                                 ("2026-12-08T10:00:00+05:30", "unverified")):
            self.assertEqual(march_fo_phase(datetime.fromisoformat(timestamp))["phase"], phase)
        with self.assertRaisesRegex(ValueError, "timezone"):
            march_fo_phase(datetime(2026, 3, 9, 12))

    def test_march_fo_expiry_counts_use_trade_dates(self):
        # March 19 is a trade date even though both March 18 and 19 settle on March 20.
        monthly = date(2026, 3, 30)
        for start, expiry, count in ((DAY, monthly, 14), (DAY, date(2026, 3, 10), 1),
                                     (date(2026, 3, 18), date(2026, 3, 20), 2), (monthly, monthly, 0)):
            schedule = march_fo_expiry_schedule(start, expiry)
            self.assertEqual(schedule["scheduled_trade_dates_after_session_through_expiry"], count)
            self.assertEqual(schedule["is_expiry_session"], start == expiry)
        self.assertEqual(march_fo_expiry_schedule(DAY, monthly)["scheduled_settlement_for_expiry_trade_date"], "2026-04-02")
        for start, expiry in ((DAY, date(2026, 3, 31)), (monthly, DAY), (date(2026, 3, 8), monthly)):
            with self.assertRaisesRegex(ValueError, "covered"):
                march_fo_expiry_schedule(start, expiry)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.version, self.sessions = load_calendar()
        self.start = int(datetime(2026, 3, 9, 9, 15, tzinfo=IST).timestamp())
        self.end = int(datetime(2026, 3, 9, 15, 30, tzinfo=IST).timestamp())

    def capture(self, underlying, day, minutes):
        # Constant numeric fields isolate the timestamp check; never used in research.
        payload = {"s": "ok", "candles": [[t, 1, 1, 1, 1, 0] for t in minutes]}
        return save_capture(self.root, HistoryRequest(underlying, day), json.dumps(payload).encode())

    def verify(self, day=DAY):
        with contextlib.redirect_stdout(output := io.StringIO()):
            rc = main(["--archive", str(self.root), "verify-session", day.isoformat()])
        return rc, json.loads(output.getvalue())

    def test_regular_and_sunday_special(self):
        for day, kind in [(DAY, "regular"), (date(2026, 2, 1), "special")]:
            rc, result = self.verify(day)
            calendar = result["sessions"][0]["calendar"]
            self.assertEqual((rc, calendar["kind"], calendar["expected_minutes"]), (1, kind, 375))
            self.assertEqual((calendar["open_ist"], calendar["close_ist"]), ("09:15", "15:30"))
            self.assertTrue(calendar["sources"])
            self.assertFalse(result["both_indices_complete"])

    def test_holiday_and_unreviewed_date(self):
        holiday = date(2026, 3, 3)
        self.capture("NIFTY", holiday, [])
        session, = coverage(self.root)["sessions"]
        self.assertEqual(session["minute_check"]["status"], "closed")
        self.assertFalse(session["raw_parquet_match"])
        self.assertEqual(self.verify(holiday)[0], 1)
        off_hours = int(datetime(2026, 3, 3, 9, 15, tzinfo=IST).timestamp())
        check = assess_minutes(self.sessions[holiday], [off_hours])
        self.assertEqual(check["unexpected_epoch"], [[off_hours, off_hours + 60]])
        self.assertEqual(self.verify(date(2026, 3, 4))[1]["sessions"][0]["calendar"]["kind"], "unknown")

    def test_march_10_schedule_and_pinned_calendar_versions(self):
        day = date(2026, 3, 10)
        code, audit = self.verify(day)
        self.assertEqual(code, 1)
        self.assertFalse(audit["both_indices_complete"])
        for session in audit["sessions"]:
            info = session["calendar"]
            self.assertEqual((info["kind"], info["open_ist"], info["close_ist"], info["expected_minutes"]),
                             ("regular", "09:15", "15:30", 375))
            self.assertEqual(info["version"], V2_SHA256)
            self.assertIn("https://nsearchives.nseindia.com/content/circulars/CMPT72632.pdf", info["sources"])
        self.assertEqual(self.verify(DAY)[1]["calendar_version"], V1_SHA256)
        legacy = coverage(self.root, requested_day=day, calendar_version=V1_SHA256)
        self.assertEqual(legacy["sessions"][0]["calendar"]["kind"], "unknown")
        with self.assertRaisesRegex(ValueError, "Unknown reviewed"):
            coverage(self.root, requested_day=DAY, calendar_version="0"*64)

    def test_march_11_to_13_require_new_calendar_and_genuine_captures(self):
        for day_number in (11, 12, 13):
            day = date(2026, 3, day_number)
            code, audit = self.verify(day)
            self.assertEqual(code, 1)
            self.assertFalse(audit["both_indices_complete"])
            self.assertEqual(audit["calendar_version"], REVIEWED_SHA256)
            for item in audit["sessions"]:
                self.assertEqual(item["quality"], "no capture")
                self.assertEqual(item["calendar"]["expected_minutes"], 375)
                self.assertEqual(item["calendar"]["kind"], "regular")
            self.assertNotIn(day, load_calendar(version=V2_SHA256)[1])

    def test_detect_missing_edges_internal_gap_and_out_of_session(self):
        starts = set(range(self.start, self.end, 60))
        starts.difference_update([self.start, self.start + 120, self.end - 60])
        starts.add(self.end)
        self.capture("NIFTY", DAY, sorted(starts))
        result = coverage(self.root)["sessions"][0]["minute_check"]
        self.assertEqual(result, dict(status="incomplete", missing_epoch=[
            [self.start, self.start + 60], [self.start + 120, self.start + 180],
            [self.end - 60, self.end]], unexpected_epoch=[[self.end, self.end + 60]]))

    def test_two_required_indices_and_archive_integrity(self):
        for name, code in [("NIFTY", 1), ("BANKNIFTY", 0)]:
            self.capture(name, DAY, range(self.start, self.end, 60))
            rc, result = self.verify()
            self.assertEqual(rc, code)
            self.assertEqual(result["both_indices_complete"], rc == 0)
            self.assertFalse(result["entries_enabled"])
        for session in result["sessions"]:
            self.assertTrue(session["raw_parquet_match"])
            self.assertEqual(session["minute_check"]["status"], "complete")
        (self.root / ".pending-interrupted").mkdir()
        self.assertFalse(self.verify()[1]["both_indices_complete"])

    def test_conflict_never_verifies(self):
        for name in ("NIFTY", "BANKNIFTY"):
            self.capture(name, DAY, range(self.start, self.end, 60))
        self.capture("NIFTY", DAY, range(self.start + 60, self.end, 60))
        rc, result = self.verify()
        self.assertEqual(rc, 1)
        self.assertIn("conflict", [s["quality"] for s in result["sessions"]])

    def test_reencoded_parquet_with_matching_checksum_but_different_values(self):
        receipt = self.capture("NIFTY", DAY, [self.start])
        folder = self.root / receipt["capture_id"]
        path = folder / "candles.parquet"
        table = pq.ParquetFile(path).read()
        pq.write_table(table.set_column(5, table.schema.field(5), pa.array([7])), path)
        manifest = json.loads((folder / "manifest.json").read_bytes())
        manifest["parquet_sha256"] = digest(path.read_bytes())
        revised = json.dumps(manifest).encode()
        (folder / "manifest.json").write_bytes(revised)
        folder.rename(self.root / digest(revised))
        rc, result = self.verify()
        self.assertEqual(rc, 1)
        self.assertEqual(len(result["archive_issues"]), 1)
        self.assertTrue(all(s["minute_check"]["status"] == "unverified" for s in result["sessions"]))

    def test_unreviewed_calendar_revision_fails_closed(self):
        other = self.root / "changed.csv"
        other.write_bytes(CALENDAR_PATH.read_bytes().replace(b"15:30", b"15:29"))
        with patch("trading.calendar.CALENDAR_PATH", other), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--archive", str(self.root), "verify-session", str(DAY)]), 2)

    def test_valid_file_checksums_with_inconsistent_provenance(self):
        for name in ("request.json", "candles.parquet"):
            receipt = self.capture("NIFTY", DAY, [self.start])
            folder = self.root / receipt["capture_id"]
            path = folder / name
            manifest = json.loads((folder / "manifest.json").read_bytes())
            if name == "request.json":
                request = json.loads(path.read_bytes())
                request["source"] = "other"
                path.write_bytes(json.dumps(request).encode())
                manifest["request_sha256"] = digest(path.read_bytes())
            else:
                table = pq.ParquetFile(path).read()
                attrs = dict(table.schema.metadata)
                attrs[b"symbol"] = b"other"
                pq.write_table(table.replace_schema_metadata(attrs), path)
                manifest["parquet_sha256"] = digest(path.read_bytes())
            revised = json.dumps(manifest).encode()
            (folder / "manifest.json").write_bytes(revised)
            folder.rename(self.root / digest(revised))
        audit = coverage(self.root)
        self.assertFalse(audit["sessions"])
        self.assertEqual(len(audit["archive_issues"]), 2)

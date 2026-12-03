"""Four unmodified public master records from the capture in DEVELOPMENT_STATUS.md."""

import json
import tempfile
import unittest
from pathlib import Path

from trading.archive import digest
from trading.contracts import MASTER_URL, inventory, verify_contracts


EXCERPT = Path(__file__).with_name("fixtures") / "fyers_nse_fo_excerpt.csv"


class ContractTests(unittest.TestCase):
    def test_public_excerpt(self):
        result = inventory(EXCERPT.read_bytes())
        self.assertEqual(result["source_rows"], 4)
        self.assertEqual(result["provider_update_dates"], ["2026-12-02"])
        for name, lot in [("BANKNIFTY", 30), ("NIFTY", 65)]:
            data = result["underlyings"][name]
            self.assertEqual(data["counts"], {"CE": 1, "PE": 1})
            self.assertEqual(data["lot_sizes"], [lot])

    def test_unknown_schema_missing_side_and_duplicate(self):
        lines = EXCERPT.read_bytes().splitlines()
        for data in [lines[:-1], lines + [lines[0]], [b"unexpected,layout"]]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                inventory(b"\n".join(data))

    def test_invalid_contract_specification(self):
        lines = EXCERPT.read_text().splitlines()
        for index, value in [(3, "0"), (4, "NaN"), (8, "0"), (15, "-1"), (16, "XX")]:
            fields = lines[0].split(",")
            fields[index] = value
            raw = "\n".join([",".join(fields), *lines[1:]]).encode()
            with self.subTest(index=index), self.assertRaises(ValueError):
                inventory(raw)

    def test_offline_reproduction_detects_changed_bytes(self):
        raw = EXCERPT.read_bytes()
        meta = dict(format_version=1, source=MASTER_URL, quality="observed",
                    raw_sha256=digest(raw), inventory=inventory(raw))
        manifest = json.dumps(meta).encode()
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            key = digest(manifest)
            folder = root / key
            folder.mkdir()
            (folder / "manifest.json").write_bytes(manifest)
            path = folder / "NSE_FO.csv"
            path.write_bytes(raw)
            self.assertEqual(verify_contracts(root, key)["capture_id"], key)
            path.write_bytes(raw + b"\n")
            with self.assertRaisesRegex(ValueError, "checksum"):
                verify_contracts(root, key)
            with self.assertRaisesRegex(ValueError, "capture ID"):
                verify_contracts(root, "..")

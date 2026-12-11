"""Focused tests for project-root .env configuration loading and precedence."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from trading.config import DEFAULT_ENV_PATH, PROJECT_ROOT, load_project_env


class ConfigLoadingTests(unittest.TestCase):
    def test_missing_env_file_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            env: dict[str, str] = {}
            loaded = load_project_env(Path(tmp) / "missing.env", environ=env)
            self.assertIsNone(loaded)
            self.assertEqual(env, {})

    def test_loads_values_ignores_comments_and_empty_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\ufeff# Comment line\n"
                "PGHOST=127.0.0.1\n"
                "PGPORT=55439\n"
                "PGDATABASE='trading_catalog'\n"
                "PGUSER=\n"
                "FYERS_APP_ID=\"APP123\"\n",
                encoding="utf-8",
            )
            env: dict[str, str] = {}
            loaded = load_project_env(env_file, environ=env)
            self.assertEqual(loaded, env_file)
            self.assertEqual(env["PGHOST"], "127.0.0.1")
            self.assertEqual(env["PGPORT"], "55439")
            self.assertEqual(env["PGDATABASE"], "trading_catalog")
            self.assertEqual(env["FYERS_APP_ID"], "APP123")
            self.assertNotIn("PGUSER", env)

    def test_explicit_environment_variables_take_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "PGDATABASE=trading_catalog\n"
                "PGPORT=55439\n"
                "MEGABULL_API_KEY=from_dotenv\n",
                encoding="utf-8",
            )
            env = {
                "PGDATABASE": "trading_catalog_test",
                "MEGABULL_API_KEY": "explicit_override",
            }
            load_project_env(env_file, environ=env)
            self.assertEqual(env["PGDATABASE"], "trading_catalog_test")
            self.assertEqual(env["MEGABULL_API_KEY"], "explicit_override")
            self.assertEqual(env["PGPORT"], "55439")

    def test_resolves_project_root_independent_of_cwd(self):
        self.assertEqual(DEFAULT_ENV_PATH, PROJECT_ROOT / ".env")
        with tempfile.TemporaryDirectory() as tmp:
            # Launch fresh Python process from an unrelated CWD with PYTHONPATH set to repo root.
            proc_env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "FYERS_", "MEGABULL_"))}
            proc_env["PYTHONPATH"] = str(PROJECT_ROOT)
            result = subprocess.run(
                [sys.executable, "-c", "import trading.config as c; print(c.DEFAULT_ENV_PATH)"],
                cwd=tmp,
                env=proc_env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(Path(result.stdout.strip()), DEFAULT_ENV_PATH)


if __name__ == "__main__":
    unittest.main()

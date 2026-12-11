"""Automatic project-root .env configuration loader.

Explicit process environment variables always take precedence over .env values.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
_LOADED_DOTENV_KEYS: set[str] = set()
_LAST_ENV_MTIME_NS: int | None = None


def load_project_env(
    env_path: Path | None = None,
    *,
    environ: dict[str, str] | None = None,
    reload_if_changed: bool = False,
) -> Path | None:
    """Load configuration from project-root .env without overriding explicit env vars.

    Resolves the project root from this module's location, independent of CWD.
    When reload_if_changed=True (for long-running services), updates only keys
    originally sourced from .env if the .env file changed on disk; explicit
    process environment variables always retain precedence.
    """
    global _LAST_ENV_MTIME_NS
    target = DEFAULT_ENV_PATH if env_path is None else Path(env_path)
    if not target.is_file():
        return None
    stat_mtime = target.stat().st_mtime_ns
    if reload_if_changed and environ is None and _LAST_ENV_MTIME_NS == stat_mtime:
        return target

    env = os.environ if environ is None else environ
    values: Mapping[str, str | None] = dotenv_values(target, encoding="utf-8-sig")
    for key, value in values.items():
        if not key or value is None or value == "":
            continue
        if key not in env or (reload_if_changed and environ is None and key in _LOADED_DOTENV_KEYS):
            env[key] = value
            if environ is None:
                _LOADED_DOTENV_KEYS.add(key)
    if environ is None:
        _LAST_ENV_MTIME_NS = stat_mtime
    return target

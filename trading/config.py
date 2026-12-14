"""Automatic project-root .env configuration loader.

The project FYERS pair takes precedence over inherited credentials.
"""

from __future__ import annotations

import os
import re
import tempfile
from threading import RLock
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
_LOCK = RLock()
_FYERS = ("FYERS_APP_ID", "FYERS_ACCESS_TOKEN")
_LOADED_DOTENV_KEYS: set[str] = set()
_LAST_ENV_MTIME_NS: int | None = None


def load_project_env(
    env_path: Path | None = None,
    *,
    environ: dict[str, str] | None = None,
    reload_if_changed: bool = False,
) -> Path | None:
    """Reload the FYERS pair together, preserving other explicit overrides."""
    with _LOCK:
        return _load(env_path, environ, reload_if_changed)


def _load(env_path, environ, reload_if_changed):
    global _LAST_ENV_MTIME_NS
    target = DEFAULT_ENV_PATH if env_path is None else Path(env_path)
    if not target.is_file():
        if environ is None and _LAST_ENV_MTIME_NS is not None:
            for key in _LOADED_DOTENV_KEYS.intersection(_FYERS):
                os.environ.pop(key, None)
            _LAST_ENV_MTIME_NS = None
        return None
    stat_mtime = target.stat().st_mtime_ns
    if reload_if_changed and environ is None and _LAST_ENV_MTIME_NS == stat_mtime:
        return target

    env = os.environ if environ is None else environ
    values: Mapping[str, str | None] = dotenv_values(target, encoding="utf-8-sig")
    if any(key in values for key in _FYERS) or (environ is None and _LOADED_DOTENV_KEYS.intersection(_FYERS)):
        for key in _FYERS:
            if not values.get(key):
                env.pop(key, None)
    for key, value in values.items():
        if not key or value is None or value == "":
            continue
        if key in _FYERS or key not in env or (reload_if_changed and environ is None and key in _LOADED_DOTENV_KEYS):
            env[key] = value
            if environ is None:
                _LOADED_DOTENV_KEYS.add(key)
    if environ is None:
        _LAST_ENV_MTIME_NS = stat_mtime
    return target


def fyers_credentials() -> tuple[str, str]:
    with _LOCK:
        load_project_env(reload_if_changed=True)
        return tuple(os.environ.get(k, "").strip() for k in _FYERS)


def save_verified_pair(target: Path, app_id: str, access_token: str) -> None:
    """Used only after successful profile verification. No secrets in argv or output."""
    original = target.read_bytes() if target.exists() else b""
    content = original.decode("utf-8-sig")
    for key, value in zip(_FYERS, (app_id, access_token)):
        if not re.fullmatch(r"[a-zA-Z0-9_.~+/=-]+", value):
            raise ValueError("Invalid FYERS credential format")
        pattern = rf"(?m)^[ \t]*(?:export[ \t]+)?{key}[ \t]*=.*$"
        content = re.sub(pattern, "", content).rstrip() + f"\n{key}={value}\n"
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".env.", suffix=".tmp", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content.encode("utf-8"))
            stream.close()
            if (target.read_bytes() if target.exists() else b"") != original:
                raise ValueError("Configuration changed during sign-in")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)

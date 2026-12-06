"""Pinned development experiment for the sign of the anchor bar's index return."""

import json
from datetime import datetime
from pathlib import Path

from .archive import json_digest
from .catalog import replay_catalog_sessions
from .index_outcomes import index_research_rows


SPEC_PATH = Path(__file__).with_name("data") / "index_return_sign_v1.json"
SPEC_SHA256 = "f9c7e4b22ffbd8766eb9d06154f69fe881847b9f6e6d27b4fe7fbe3083ad598f"


def experiment_plan():
    specification = json.loads(SPEC_PATH.read_bytes())
    if json_digest(specification) != SPEC_SHA256:
        raise ValueError("Index experiment specification differs from its registered digest")
    days = sorted(specification["sessions"])
    folds = [dict(training=days[:i], evaluation=days[i]) for i in range(1, len(days))]
    return dict(specification=specification, specification_sha256=SPEC_SHA256, folds=folds,
                evidence="DEVELOPMENT ONLY", decision="NO TRADE", entries_enabled=False)


def _development_rows(root, spec):
    pins = spec["sessions"]
    timeline = replay_catalog_sessions(root, list(pins.values()), datetime.fromisoformat(spec["as_of"]),
                                       inventory_sha256=spec["archive_inventory_sha256"])
    sessions = [(s["session"], s["replay_id"]) for s in timeline["sessions"]]
    if (sessions != sorted(pins.items()) or timeline["bar_minutes"] != spec["bar_minutes"]
            or timeline["source"] != spec["source"]):
        raise ValueError("Index replay does not match the registered development sessions")
    research = index_research_rows(timeline, spec["window_bars"], spec["horizon_minutes"])
    if research["rows_sha256"] != spec["research_rows_sha256"]:
        raise ValueError("Research rows differ from the registered development data")
    return research

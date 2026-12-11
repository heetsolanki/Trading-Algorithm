"""Descriptive, paired-session comparisons for the frozen index software fixture."""

import json
from decimal import Decimal, localcontext
from pathlib import Path

from .archive import json_digest
from .history import _unique_keys
from .index_features import CALCULATION, fraction_text
from .index_sensitivity import score_sensitivity_fixture, sensitivity_plan


PROTOCOL_PATH = Path(__file__).with_name("data") / "index_family_comparison_fixture_v1.json"
PROTOCOL_SHA256 = "ce688e80a3ce3e5a74a59e80777a797537da70cc9c08cc681548fa72ee8ac6d9"


def comparison_protocol():
    protocol = json.loads(PROTOCOL_PATH.read_bytes(), object_pairs_hook=_unique_keys)
    if json_digest(protocol) != PROTOCOL_SHA256 or json_digest(sensitivity_plan()) != protocol["family_plan_sha256"]:
        raise ValueError("Comparison protocol or family differs from its declaration")
    return protocol


def _session_contrasts(folds, protocol, sampling):
    references = protocol["reference_mae_fields"]
    totals = dict.fromkeys(references, Decimal(0))
    sessions = []
    for fold in folds:
        scores = {symbol: fold["symbols"][symbol][sampling] for symbol in protocol["indices"]}
        counts = {symbol: score["scored_rows"] for symbol, score in scores.items()}
        if any(count <= 0 for count in counts.values()):
            raise ValueError("Both indices need scored outcomes for a paired session")
        contrasts = {}
        for reference in references:
            paired = sum(Decimal(score["feature_mae"]) - Decimal(score[reference]) for score in scores.values()) / len(scores)
            totals[reference] += paired
            contrasts[reference] = fraction_text(paired)
        sessions.append(dict(session=fold["evaluation"], scored_rows_by_index=counts, mae_differences=contrasts))
    return dict(sampling=sampling, sessions=sessions,
                mean_mae_differences={ref: fraction_text(total / len(sessions)) for ref, total in totals.items()})


def compare_family_fixture():
    protocol = comparison_protocol()
    family = dict(score_sensitivity_fixture())
    key = family.pop("report_sha256")
    if key != protocol["family_report_sha256"] or json_digest(family) != key:
        raise ValueError("Fixture scores differ from the report bound to the comparison protocol")
    days = sorted(family["plan"]["sessions_ist"])[1:]
    variants = []
    with localcontext(CALCULATION):
        for variant in family["variants"]:
            comparisons = [_session_contrasts(variant["folds"], protocol, sampling) for sampling in protocol["sampling"]]
            variants.append(dict(minimum_group_rows=variant["minimum_group_rows"], comparisons=comparisons))
    result = dict(protocol=protocol, protocol_sha256=PROTOCOL_SHA256, family_report_sha256=key,
                  evaluation_sessions=days, evaluation_session_count=len(days), independent_session_count=None,
                  inference="INSUFFICIENT INDEPENDENT EVIDENCE", variants=variants,
                  evidence="SOFTWARE FIXTURE", decision="NO TRADE", entries_enabled=False)
    return dict(result, report_sha256=json_digest(result))

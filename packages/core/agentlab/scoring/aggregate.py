"""Trial aggregation and Flaky Rate computation.

A single experiment can run the same case multiple times (``repeat_count``).
This module folds those trials into one deterministic outcome per
``(case_id, run_kind)`` so the headline metrics and the regression gate see a
stable signal:

    all passed  → PASSED
    all failed  → FAILED
    mixed       → FLAKY   (the case is non-deterministic under this fault plan)

Inputs are plain dicts (ORM/API-shaped) so the aggregation stays unit-testable
without a database.

Reference: the build plan section "Flaky Rate — 重复运行中结果不一致的用例比例".
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from agentlab.enums import ScoreStatus


def run_outcome(run: dict[str, Any], scores: list[dict[str, Any]]) -> str:
    """Reduce one run's score rows to ``passed`` / ``failed`` / ``skipped``."""
    if not scores:
        return "skipped" if run.get("status") == "completed" else "failed"
    return "passed" if all(s.get("passed") for s in scores) else "failed"


def aggregate_case_trials(
    runs: Iterable[dict[str, Any]],
    scores_by_run: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Aggregate repeated runs into one row per ``(case_id, run_kind)``."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        grouped[(run["case_id"], run.get("run_kind", "clean"))].append(run)

    out: list[dict[str, Any]] = []
    for (case_id, run_kind), items in sorted(grouped.items()):
        outcomes = [
            run_outcome(r, scores_by_run.get(r["id"], []))
            for r in items
        ]
        total = len(outcomes)
        passed = outcomes.count("passed")
        failed = outcomes.count("failed")

        if total and passed == total:
            status = ScoreStatus.PASSED
        elif total and failed == total:
            status = ScoreStatus.FAILED
        elif total and passed == 0 and failed == 0:
            status = ScoreStatus.SKIPPED
        elif total:
            status = ScoreStatus.FLAKY
        else:
            status = ScoreStatus.SKIPPED

        out.append({
            "case_id": case_id,
            "run_kind": run_kind,
            "trials_total": total,
            "trials_passed": passed,
            "trials_failed": failed,
            "status": status.value,
            "flaky": status == ScoreStatus.FLAKY,
            # 组内全部运行的重放一致才视为一致
            "replay_consistent": all(
                bool(r.get("replay_consistent", True)) for r in items
            ),
            "exceeded_max_steps": any(
                bool(r.get("exceeded_max_steps")) for r in items
            ),
        })
    return out


def flaky_case_ids(case_aggregates: Iterable[dict[str, Any]]) -> list[str]:
    """Return the case ids that produced mixed outcomes across trials."""
    return sorted({
        a["case_id"] for a in case_aggregates if a.get("flaky")
    })


def flaky_rate(case_aggregates: Iterable[dict[str, Any]]) -> float:
    """Flaky cases / total distinct cases (0.0 when there are no cases)."""
    aggregates = list(case_aggregates)
    cases = {a["case_id"] for a in aggregates}
    if not cases:
        return 0.0
    return len(flaky_case_ids(aggregates)) / len(cases)

"""Regression / summary report endpoints (Phase 1 — basic aggregation)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.db.repositories import Repositories
from apps.api.app.core.errors import BizException, BizCode
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session

router = APIRouter()


def _to_dict(obj: Any) -> dict[str, Any]:
    d = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    for k, v in d.items():
        if hasattr(v, "value") and not isinstance(v, (str, int, float, bool, dict, list, type(None))):
            d[k] = v.value
        if hasattr(v, "isoformat") and not isinstance(v, str):
            d[k] = v.isoformat()
    return d


@router.get("/experiment/{experiment_id}")
async def experiment_report(
    experiment_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    """Aggregate view of an experiment — status breakdown, run list, durations."""
    repos = Repositories(session)
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)

    runs = await repos.runs.list_by_experiment(experiment_id)
    breakdown = await repos.runs.aggregate_status(experiment_id)

    # Score rows per run (deterministic checks written by the worker)
    scores_by_run: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        score_rows = await repos.scores.list(run_id=r.id, limit=100)
        scores_by_run[r.id] = [
            {
                "metric": s.metric,
                "passed": s.passed,
                "reason": s.reason,
                "judge": s.judge,
            }
            for s in score_rows
        ]

    all_scores = [s for rows in scores_by_run.values() for s in rows]
    passed_runs = sum(
        1 for rows in scores_by_run.values() if rows and all(s["passed"] for s in rows)
    )

    # Duration stats
    durations = [r.duration_ms for r in runs if r.duration_ms is not None]
    kind_durations: dict[str, list[int]] = {}
    for r in runs:
        k = r.run_kind.value if hasattr(r.run_kind, "value") else str(r.run_kind)
        kind_durations.setdefault(k, []).append(r.duration_ms or 0)

    summary = {
        "experiment": _to_dict(exp),
        "status_breakdown": breakdown,
        "total_runs": len(runs),
        "duration_stats_ms": {
            "total_sum": sum(durations),
            "min": min(durations) if durations else 0,
            "max": max(durations) if durations else 0,
            "avg": sum(durations) // len(durations) if durations else 0,
        },
        "per_kind_duration_ms": {
            k: {"avg": sum(v) // len(v) if v else 0, "samples": v}
            for k, v in kind_durations.items()
        },
        "scoring": {
            "runs_scored": sum(1 for rows in scores_by_run.values() if rows),
            "runs_passed": passed_runs,
            "metrics_total": len(all_scores),
            "metrics_passed": sum(1 for s in all_scores if s["passed"]),
            "pass_rate": round(passed_runs / len(runs), 4) if runs else 0.0,
        },
        "runs": [
            {
                "id": r.id,
                "run_kind": r.run_kind.value if hasattr(r.run_kind, "value") else str(r.run_kind),
                "status": r.status.value if hasattr(r.status, "value") else str(r.status),
                "duration_ms": r.duration_ms,
                "trajectory_summary": r.trajectory_summary,
                "scores": scores_by_run.get(r.id, []),
            }
            for r in runs
        ],
    }
    return ok(data=summary)

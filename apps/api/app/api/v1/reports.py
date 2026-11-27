"""Experiment reports, baselines and version regression endpoints.

Phase 2 adds:
    * trial aggregation + Flaky Rate on the experiment report
    * baseline snapshots
    * baseline ↔ candidate regression reports with the quality gate
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.db.repositories import Repositories
from agentlab.scoring.reporting import (
    build_experiment_report,
    build_regression_report,
    capture_baseline,
)
from apps.api.app.core.errors import BizException, BizCode
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session

router = APIRouter()


class BaselineCreate(BaseModel):
    experiment_id: str


class CompareRequest(BaseModel):
    baseline_id: str
    candidate_experiment_id: str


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
    report = await build_experiment_report(repos, experiment_id)

    run_rows_by_id = {row["id"]: row for row in report.run_rows}
    all_scores = [s for rows in report.scores_by_run.values() for s in rows]
    passed_runs = sum(
        1 for rows in report.scores_by_run.values()
        if rows and all(s["passed"] for s in rows)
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
        "metrics": report.metrics.to_dict(),
        "flaky_cases": report.flaky_cases,
        "per_case": report.per_case,
        "scoring": {
            "runs_scored": sum(1 for rows in report.scores_by_run.values() if rows),
            "runs_passed": passed_runs,
            "metrics_total": len(all_scores),
            "metrics_passed": sum(1 for s in all_scores if s["passed"]),
            "pass_rate": round(passed_runs / len(runs), 4) if runs else 0.0,
        },
        "runs": [
            {
                "id": r.id,
                "case_id": r.case_id,
                "run_kind": r.run_kind.value if hasattr(r.run_kind, "value") else str(r.run_kind),
                "status": r.status.value if hasattr(r.status, "value") else str(r.status),
                "duration_ms": r.duration_ms,
                "trajectory_summary": r.trajectory_summary,
                "fault_injection": run_rows_by_id.get(r.id, {}).get("fault_injection", {}),
                "scores": report.scores_by_run.get(r.id, []),
            }
            for r in runs
        ],
    }
    return ok(data=summary)


# ---------------------------------------------------------------------------
# Baselines + version regression
# ---------------------------------------------------------------------------


@router.post("/baselines")
async def create_baseline(
    payload: BaselineCreate, session: AsyncSession = Depends(get_session)
) -> dict:
    """Snapshot an experiment's metrics as a reusable baseline."""
    repos = Repositories(session)
    exp = await repos.experiments.get(payload.experiment_id)
    if exp is None:
        raise BizException(
            BizCode.NOT_FOUND,
            f"experiment {payload.experiment_id} not found",
            status_code=404,
        )
    baseline = await capture_baseline(repos, payload.experiment_id)
    await session.commit()
    return ok(data=_to_dict(baseline), message="baseline captured")


@router.get("/baselines/{baseline_id}")
async def get_baseline(
    baseline_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    baseline = await repos.baselines.get(baseline_id)
    if baseline is None:
        raise BizException(
            BizCode.NOT_FOUND, f"baseline {baseline_id} not found", status_code=404
        )
    return ok(data=_to_dict(baseline))


@router.post("/compare")
async def compare(
    payload: CompareRequest, session: AsyncSession = Depends(get_session)
) -> dict:
    """Compare a candidate experiment against a baseline; persist the report."""
    repos = Repositories(session)
    try:
        report = await build_regression_report(
            repos,
            baseline_id=payload.baseline_id,
            candidate_experiment_id=payload.candidate_experiment_id,
        )
    except ValueError as e:
        raise BizException(BizCode.NOT_FOUND, str(e), status_code=404) from e
    await session.commit()
    return ok(data=_to_dict(report), message="compared")


@router.get("/regressions/{report_id}")
async def get_regression(
    report_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    report = await repos.reports.get(report_id)
    if report is None:
        raise BizException(
            BizCode.NOT_FOUND, f"regression report {report_id} not found", status_code=404
        )
    return ok(data=_to_dict(report))


@router.get("/regressions")
async def list_regressions(
    baseline_id: str | None = None,
    experiment_id: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    repos = Repositories(session)
    filters: dict[str, Any] = {}
    if baseline_id:
        filters["baseline_id"] = baseline_id
    if experiment_id:
        filters["candidate_experiment_id"] = experiment_id
    items = await repos.reports.list(limit=100, **filters)
    return ok(data=[_to_dict(r) for r in items])

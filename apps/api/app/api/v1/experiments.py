"""Experiment lifecycle endpoints.

Phase 1: ``POST /experiments/{id}/submit`` executes inline (async, awaits the
worker core).  Celery broker is optional — Phase 2 will switch to
``run_experiment.delay()`` once Redis is always up.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.db.repositories import Repositories
from apps.api.app.core.errors import BizException, BizCode
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session

router = APIRouter()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class ExperimentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=512)
    agent_id: str
    agent_version_id: str
    suite_id: str
    fault_plan_id: str | None = None
    repeat_count: int = Field(default=1, ge=1, le=100)
    enable_mitigation: bool = False
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    description: str | None = None


class FaultPlanCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    version: int = Field(default=1, ge=1)
    faults: list[dict[str, Any]] = Field(default_factory=list)
    description: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_dict(obj: Any) -> dict[str, Any]:
    d = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    for k, v in d.items():
        if hasattr(v, "value") and not isinstance(v, (str, int, float, bool, dict, list, type(None))):
            d[k] = v.value
        if hasattr(v, "isoformat") and not isinstance(v, str):
            d[k] = v.isoformat()
    return d


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("")
async def list_experiments(session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    items = await repos.experiments.list(limit=100)
    return ok(data=[_to_dict(e) for e in items])


@router.post("")
async def create_experiment(
    payload: ExperimentCreate, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    # FK checks
    await repos.agents.get(payload.agent_id) or _raise(BizCode.NOT_FOUND, f"agent {payload.agent_id}")
    await repos.versions.get(payload.agent_version_id) or _raise(BizCode.NOT_FOUND, f"version {payload.agent_version_id}")
    await repos.suites.get(payload.suite_id) or _raise(BizCode.NOT_FOUND, f"suite {payload.suite_id}")
    if payload.fault_plan_id:
        await repos.fault_plans.get(payload.fault_plan_id) or _raise(BizCode.NOT_FOUND, f"fault_plan {payload.fault_plan_id}")

    obj = await repos.experiments.create(**payload.model_dump())
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    obj = await repos.experiments.get(experiment_id)
    if obj is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    runs = await repos.runs.list_by_experiment(experiment_id)
    data = {**_to_dict(obj), "runs": [_to_dict(r) for r in runs]}
    return ok(data=data)


@router.post("/{experiment_id}/submit")
async def submit_experiment(experiment_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    """Execute the experiment inline — blocks until all runs finish.

    Phase 1:  no Celery broker dependency.  The worker async core runs in the
    same event loop as the FastAPI server.  Subsequent phases will switch to
    fire-and-forget via ``run_experiment.delay()`` once the broker is always up.
    """
    repos = Repositories(session)
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    if exp.status.value not in ("draft", "queued"):
        raise BizException(BizCode.EXPERIMENT_INVALID_STATE, f"cannot submit experiment in state {exp.status.value}", status_code=400)

    # Import lazily — worker pulls LangGraph heavy deps
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    outcome = await _execute_experiment_async(experiment_id)
    return ok(data=outcome, message="completed")


@router.get("/{experiment_id}/runs")
async def list_experiment_runs(experiment_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    runs = await repos.runs.list_by_experiment(experiment_id)
    breakdown = await repos.runs.aggregate_status(experiment_id)
    return ok(data={"runs": [_to_dict(r) for r in runs], "status_breakdown": breakdown})


# ---------------------------------------------------------------------------
# Fault plans (nested under experiments for discoverability)
# ---------------------------------------------------------------------------


@router.get("/fault-plans")
async def list_fault_plans(session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    items = await repos.fault_plans.list(limit=100)
    return ok(data=[_to_dict(p) for p in items])


@router.post("/fault-plans")
async def create_fault_plan(
    payload: FaultPlanCreate, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    obj = await repos.fault_plans.create(**payload.model_dump())
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


# ---------------------------------------------------------------------------
# Private
# ---------------------------------------------------------------------------


def _raise(code: BizCode, msg: str) -> None:
    raise BizException(code, msg, status_code=404)

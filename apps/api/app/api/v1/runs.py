"""Run-level endpoints — checkpoint fork (Phase 2)."""

from __future__ import annotations

from typing import Any

from agentlab.db.repositories import Repositories
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.app.core.errors import BizCode, BizException
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session

router = APIRouter()


class ForkRequest(BaseModel):
    checkpoint_id: str | None = None
    state_patch: dict[str, Any] = Field(default_factory=dict)
    fork_thread_id: str | None = None


def _to_dict(obj: Any) -> dict[str, Any]:
    d = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    for k, v in d.items():
        scalar_types = (str, int, float, bool, dict, list, type(None))
        if hasattr(v, "value") and not isinstance(v, scalar_types):
            d[k] = v.value
        if hasattr(v, "isoformat") and not isinstance(v, str):
            d[k] = v.isoformat()
    return d


@router.get("/{run_id}")
async def get_run(run_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    run = await repos.runs.get(run_id)
    if run is None:
        raise BizException(BizCode.NOT_FOUND, f"run {run_id} not found", status_code=404)
    return ok(data=_to_dict(run))


@router.post("/{run_id}/fork")
async def fork_run(
    run_id: str,
    payload: ForkRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Fork a new run from this run's checkpoint (original thread untouched)."""
    repos = Repositories(session)
    source = await repos.runs.get(run_id)
    if source is None:
        raise BizException(BizCode.NOT_FOUND, f"run {run_id} not found", status_code=404)
    if not source.checkpoint_id and not (payload and payload.checkpoint_id):
        raise BizException(
            BizCode.VALIDATION_ERROR, f"run {run_id} has no checkpoint_id", status_code=400
        )

    body = payload or ForkRequest()
    from apps.worker.agentlab_worker.tasks.experiment import _execute_fork_run_async

    result = await _execute_fork_run_async(
        source_run_id=run_id,
        checkpoint_id=body.checkpoint_id,
        state_patch=body.state_patch,
        fork_thread_id=body.fork_thread_id,
    )
    return ok(data=result, message="forked")

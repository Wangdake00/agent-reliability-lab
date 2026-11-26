"""Experiment lifecycle endpoints.

Phase 1: ``POST /experiments/{id}/submit`` executes inline (async, awaits the
worker core).  Celery broker is optional — Phase 2 will switch to
``run_experiment.delay()`` once Redis is always up.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.db.repositories import Repositories
from agentlab.enums import ExperimentStatus
from agentlab.scoring.progress import build_progress_snapshot
from apps.api.app.core.errors import BizException, BizCode
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session, get_session_factory

router = APIRouter()

# 持有后台任务引用，避免 asyncio 回收正在执行的实验
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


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
    # Phase 3 — 实验预算与工具策略（写入 metadata，不新增数据库列）
    budget: dict[str, Any] | None = None
    tool_allowlist: list[str] | None = None
    tool_denylist: list[str] | None = None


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

    data = payload.model_dump(
        exclude={"budget", "tool_allowlist", "tool_denylist"}
    )
    metadata: dict[str, Any] = {}
    if payload.budget:
        metadata["budget"] = payload.budget
    if payload.tool_allowlist is not None:
        metadata["tool_allowlist"] = payload.tool_allowlist
    if payload.tool_denylist is not None:
        metadata["tool_denylist"] = payload.tool_denylist
    if metadata:
        data["metadata"] = metadata

    obj = await repos.experiments.create(**data)
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


# ---------------------------------------------------------------------------
# Fault plans — 固定路径必须先于 "/{experiment_id}" 注册，否则会被路径参数捕获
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


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    obj = await repos.experiments.get(experiment_id)
    if obj is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    runs = await repos.runs.list_by_experiment(experiment_id)
    data = {**_to_dict(obj), "runs": [_to_dict(r) for r in runs]}
    return ok(data=data)


@router.get("/{experiment_id}/progress")
async def get_experiment_progress(
    experiment_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    """Point-in-time progress snapshot (used by polling and tests)."""
    repos = Repositories(session)
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    runs = await repos.runs.list_by_experiment(experiment_id)
    return ok(data=build_progress_snapshot(exp, runs))


@router.get("/{experiment_id}/progress/stream")
async def stream_experiment_progress(experiment_id: str) -> StreamingResponse:
    """Server-Sent Events: push progress until the experiment reaches a terminal state.

    The stream is read-only; each poll uses a fresh session so it never holds a
    connection open for the lifetime of the experiment.
    """

    async def _events():
        factory = get_session_factory()
        last_payload: str | None = None
        try:
            while True:
                async with factory() as sess:
                    repos = Repositories(sess)
                    exp = await repos.experiments.get(experiment_id)
                    if exp is None:
                        yield (
                            "event: error\n"
                            f"data: {json.dumps({'error': 'experiment not found'})}\n\n"
                        )
                        return
                    runs = await repos.runs.list_by_experiment(experiment_id)
                    snapshot = build_progress_snapshot(exp, runs)

                payload = json.dumps(snapshot, ensure_ascii=False, default=str)
                if payload != last_payload:
                    yield f"event: progress\ndata: {payload}\n\n"
                    last_payload = payload
                if snapshot["terminal"]:
                    yield f"event: done\ndata: {payload}\n\n"
                    return
                # 心跳注释，避免代理层因空闲断开
                yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:  # 客户端断开
            raise

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{experiment_id}/submit")
async def submit_experiment(
    experiment_id: str,
    background: bool = False,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Submit an experiment.

    Default (``background=false``) executes inline and blocks until all runs
    finish — the Phase 1 behaviour.  ``background=true`` marks the experiment
    ``queued``, schedules the async worker core, and returns immediately so the
    client can subscribe to ``/progress/stream``.
    """
    repos = Repositories(session)
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    if exp.status.value not in ("draft", "queued"):
        raise BizException(BizCode.EXPERIMENT_INVALID_STATE, f"cannot submit experiment in state {exp.status.value}", status_code=400)

    # Import lazily — worker pulls LangGraph heavy deps
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    if background:
        await repos.experiments.set_status(experiment_id, ExperimentStatus.QUEUED)
        await session.commit()

        async def _run() -> None:
            try:
                await _execute_experiment_async(experiment_id)
            except Exception:  # noqa: BLE001 - task must not crash silently in the API loop
                import structlog

                structlog.get_logger(__name__).exception(
                    "experiment.background_failed", experiment_id=experiment_id
                )

        task = asyncio.create_task(_run())
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
        return ok(
            data={
                "experiment_id": experiment_id,
                "status": "queued",
                "background": True,
                "progress_url": f"{experiment_id}/progress/stream",
            },
            message="queued",
        )

    outcome = await _execute_experiment_async(experiment_id)
    return ok(data=outcome, message="completed")


@router.post("/{experiment_id}/cancel")
async def cancel_experiment(
    experiment_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    """Request cancellation — the worker stops at the next run boundary.

    draft/queued/running 可取消；已进入终态的实验拒绝。标记
    ``metadata.cancel_requested`` 后立刻把实验置为 cancelled，正在执行的
    run 会在安全点（当前 run 结束）收尾，剩余 run 由 worker 统一置 cancelled。
    """
    repos = Repositories(session)
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise BizException(BizCode.NOT_FOUND, f"experiment {experiment_id} not found", status_code=404)
    if exp.status.value not in ("draft", "queued", "running"):
        raise BizException(
            BizCode.EXPERIMENT_INVALID_STATE,
            f"cannot cancel experiment in state {exp.status.value}",
            status_code=400,
        )

    await repos.experiments.update_metadata(experiment_id, cancel_requested=True)
    await repos.experiments.set_status(experiment_id, ExperimentStatus.CANCELLED)
    await session.commit()
    return ok(
        data={"experiment_id": experiment_id, "status": "cancelled"},
        message="cancel requested",
    )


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
# Private
# ---------------------------------------------------------------------------


def _raise(code: BizCode, msg: str) -> None:
    raise BizException(code, msg, status_code=404)

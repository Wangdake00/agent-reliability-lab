"""Async Repository layer — bridges domain ↔ ORM ↔ PostgreSQL.

All repos accept an ``AsyncSession`` as their first argument and return ORM
models (or lists thereof).  ``agents.db.session.get_session`` is the FastAPI
dependency that produces the session.

Design notes:
    * Identity-map friendly:  Session caches objects automatically.
    * No domain-model → ORM conversion helpers yet — the API layer can call
      ``ORM.model_dump()`` or build Pydantic manually.  When we add domain
      ↔ ORM converters later they live here too.
    * Primary keys are the standard UUID string stored in :class:`Base`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Generic, Type, TypeVar
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.enums import ExperimentStatus, RunStatus
from agentlab.db.models import (
    AgentORM,
    AgentVersionORM,
    BaselineORM,
    ExperimentORM,
    FaultPlanORM,
    RegressionReportORM,
    RunEventORM,
    RunORM,
    ScoreORM,
    TestCaseORM,
    TestSuiteORM,
)

ORM = TypeVar("ORM")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class BaseRepository(Generic[ORM]):
    """Generic CRUD base for one ORM table."""

    model: Type[ORM]  # subclasses must set

    def __init__(self, session: AsyncSession) -> None:
        self.s = session

    async def create(self, **fields: Any) -> ORM:
        obj = self.model(id=uuid4().hex, **fields)
        self.s.add(obj)
        await self.s.flush()  # assign id without committing
        return obj

    async def get(self, obj_id: str) -> ORM | None:
        return await self.s.get(self.model, obj_id)

    async def list(self, *, limit: int = 100, offset: int = 0, **filters: Any) -> list[ORM]:
        stmt = select(self.model).offset(offset).limit(limit).order_by(self.model.created_at.desc())
        for key, val in filters.items():
            stmt = stmt.where(getattr(self.model, key) == val)
        result = await self.s.execute(stmt)
        return list(result.scalars().all())

    async def delete(self, obj_id: str) -> bool:
        obj = await self.get(obj_id)
        if obj is None:
            return False
        await self.s.delete(obj)
        await self.s.flush()
        return True


# ---------------------------------------------------------------------------
# Agents / Versions
# ---------------------------------------------------------------------------


class AgentRepository(BaseRepository[AgentORM]):
    model = AgentORM


class AgentVersionRepository(BaseRepository[AgentVersionORM]):
    model = AgentVersionORM


# ---------------------------------------------------------------------------
# Test Suite / Case
# ---------------------------------------------------------------------------


class TestSuiteRepository(BaseRepository[TestSuiteORM]):
    model = TestSuiteORM


class TestCaseRepository(BaseRepository[TestCaseORM]):
    model = TestCaseORM

    async def list_for_suite(self, suite_id: str) -> list[TestCaseORM]:
        stmt = (
            select(self.model)
            .where(self.model.suite_id == suite_id)
            .order_by(self.model.created_at.asc())
        )
        result = await self.s.execute(stmt)
        return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Fault Plan
# ---------------------------------------------------------------------------


class FaultPlanRepository(BaseRepository[FaultPlanORM]):
    model = FaultPlanORM


# ---------------------------------------------------------------------------
# Experiment
# ---------------------------------------------------------------------------


class ExperimentRepository(BaseRepository[ExperimentORM]):
    model = ExperimentORM

    async def set_status(self, experiment_id: str, status: ExperimentStatus) -> ExperimentORM | None:
        obj = await self.get(experiment_id)
        if obj is None:
            return None
        obj.status = status
        obj.updated_at = _now_utc()
        await self.s.flush()
        return obj

    async def update_metadata(self, experiment_id: str, **fields: Any) -> ExperimentORM | None:
        """Merge ``fields`` into the experiment's JSON metadata column."""
        obj = await self.get(experiment_id)
        if obj is None:
            return None
        merged = dict(obj.metadata or {})
        merged.update(fields)
        obj.metadata = merged
        obj.updated_at = _now_utc()
        await self.s.flush()
        return obj


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


class RunRepository(BaseRepository[RunORM]):
    model = RunORM

    async def create_run(self, **fields: Any) -> RunORM:
        """Create a run — enforces dedup_key uniqueness on the DB side.

        If a run with the same ``dedup_key`` already exists, that existing row
        is returned instead of creating a duplicate.
        """
        dedup_key = fields.get("dedup_key")
        if dedup_key:
            stmt = select(self.model).where(self.model.dedup_key == dedup_key).limit(1)
            existing = (await self.s.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                return existing
        obj = self.model(id=uuid4().hex, **fields)
        self.s.add(obj)
        await self.s.flush()
        return obj

    async def set_status(
        self, run_id: str, status: RunStatus, *, error_message: str | None = None
    ) -> RunORM | None:
        obj = await self.get(run_id)
        if obj is None:
            return None
        obj.status = status
        obj.updated_at = _now_utc()
        if error_message is not None:
            obj.error_message = error_message
        if status in (RunStatus.RUNNING,):
            obj.started_at = obj.started_at or _now_utc()
        if status in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.TIMEOUT):
            obj.finished_at = _now_utc()
            if obj.started_at:
                obj.duration_ms = int(
                    (obj.finished_at - obj.started_at).total_seconds() * 1000
                )
        await self.s.flush()
        return obj

    async def update_on_complete(
        self,
        run_id: str,
        *,
        thread_id: str | None = None,
        checkpoint_id: str | None = None,
        trajectory_summary: dict | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        total_cost_usd: float = 0.0,
    ) -> RunORM | None:
        obj = await self.get(run_id)
        if obj is None:
            return None
        if thread_id is not None:
            obj.thread_id = thread_id
        if checkpoint_id is not None:
            obj.checkpoint_id = checkpoint_id
        if trajectory_summary is not None:
            obj.trajectory_summary = trajectory_summary
        obj.input_tokens = input_tokens
        obj.output_tokens = output_tokens
        obj.total_cost_usd = total_cost_usd
        obj.status = RunStatus.COMPLETED
        obj.updated_at = _now_utc()
        obj.finished_at = _now_utc()
        if obj.started_at:
            obj.duration_ms = int((obj.finished_at - obj.started_at).total_seconds() * 1000)
        await self.s.flush()
        return obj

    async def update_metadata(self, run_id: str, **fields: Any) -> RunORM | None:
        """Merge ``fields`` into the run's JSON metadata column."""
        obj = await self.get(run_id)
        if obj is None:
            return None
        merged = dict(obj.metadata or {})
        merged.update(fields)
        obj.metadata = merged
        obj.updated_at = _now_utc()
        await self.s.flush()
        return obj

    async def list_by_experiment(self, experiment_id: str) -> list[RunORM]:
        stmt = (
            select(self.model)
            .where(self.model.experiment_id == experiment_id)
            .order_by(self.model.run_kind.asc(), self.model.trial_no.asc())
        )
        result = await self.s.execute(stmt)
        return list(result.scalars().all())

    async def aggregate_status(self, experiment_id: str) -> dict[str, int]:
        runs = await self.list_by_experiment(experiment_id)
        counts: dict[str, int] = {s.value: 0 for s in RunStatus}
        for r in runs:
            counts[r.status.value] += 1
        return counts


# ---------------------------------------------------------------------------
# Run Event / Score / Baseline / Regression — thin for now
# ---------------------------------------------------------------------------


class RunEventRepository(BaseRepository[RunEventORM]):
    model = RunEventORM

    async def log(
        self,
        run_id: str,
        event_type: str,
        *,
        node_name: str | None = None,
        tool_name: str | None = None,
        call_index: int | None = None,
        fault_id: str | None = None,
        payload: dict | None = None,
    ) -> RunEventORM:
        obj = self.model(
            id=uuid4().hex,
            run_id=run_id,
            event_type=event_type,
            node_name=node_name,
            tool_name=tool_name,
            call_index=call_index,
            fault_id=fault_id,
            payload=payload or {},
        )
        self.s.add(obj)
        await self.s.flush()
        return obj


class ScoreRepository(BaseRepository[ScoreORM]):
    model = ScoreORM


class BaselineRepository(BaseRepository[BaselineORM]):
    model = BaselineORM


class RegressionReportRepository(BaseRepository[RegressionReportORM]):
    model = RegressionReportORM


# ---------------------------------------------------------------------------
# Convenience aggregate
# ---------------------------------------------------------------------------


class Repositories:
    """Bundles every repo so callers only need one instance to access all."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.agents = AgentRepository(session)
        self.versions = AgentVersionRepository(session)
        self.suites = TestSuiteRepository(session)
        self.cases = TestCaseRepository(session)
        self.fault_plans = FaultPlanRepository(session)
        self.experiments = ExperimentRepository(session)
        self.runs = RunRepository(session)
        self.run_events = RunEventRepository(session)
        self.scores = ScoreRepository(session)
        self.baselines = BaselineRepository(session)
        self.reports = RegressionReportRepository(session)


__all__ = [
    "AgentRepository",
    "AgentVersionRepository",
    "BaselineRepository",
    "ExperimentRepository",
    "FaultPlanRepository",
    "RegressionReportRepository",
    "Repositories",
    "RunEventRepository",
    "RunRepository",
    "ScoreRepository",
    "TestCaseRepository",
    "TestSuiteRepository",
]

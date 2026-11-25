"""SQLAlchemy ORM models.

These are *persistence* models mirroring the domain models in
:mod:`agentlab.models.domain`.  Domain models are framework-agnostic and
are what the rest of the codebase talks about; ORM models live here only
to bridge to PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from agentlab.enums import (
    AgentAdapterType,
    EventType,
    ExperimentStatus,
    FaultLayer,
    FaultType,
    RegressionStatus,
    RunKind,
    RunStatus,
    ScoreStatus,
)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

class AgentORM(Base):
    __tablename__ = "agents"

    name: Mapped[str] = mapped_column(String(256), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    adapter_type: Mapped[AgentAdapterType] = mapped_column(Enum(AgentAdapterType))
    config_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)

    versions: Mapped[list["AgentVersionORM"]] = relationship(back_populates="agent", cascade="all, delete-orphan")


class AgentVersionORM(Base):
    __tablename__ = "agent_versions"

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    version_tag: Mapped[str] = mapped_column(String(128), index=True)
    git_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    graph_config: Mapped[dict] = mapped_column(JSON, default=dict)
    prompt_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    changelog: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)

    agent: Mapped["AgentORM"] = relationship(back_populates="versions")

    __table_args__ = (UniqueConstraint("agent_id", "version_tag", name="uq_agent_version_tag"),)


# ---------------------------------------------------------------------------
# Test Suite / Case
# ---------------------------------------------------------------------------

class TestSuiteORM(Base):
    __tablename__ = "test_suites"

    name: Mapped[str] = mapped_column(String(256), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    version_tag: Mapped[str] = mapped_column(String(64), default="v1")
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)


class TestCaseORM(Base):
    __tablename__ = "test_cases"

    suite_id: Mapped[str] = mapped_column(ForeignKey("test_suites.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(512))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    input: Mapped[dict] = mapped_column(JSON)
    expected: Mapped[dict] = mapped_column(JSON, default=dict)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------------------
# Fault Plan
# ---------------------------------------------------------------------------

class FaultPlanORM(Base):
    __tablename__ = "fault_plans"

    name: Mapped[str] = mapped_column(String(256), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    faults: Mapped[list[dict]] = mapped_column(JSON, default=list)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------------------
# Experiment / Run
# ---------------------------------------------------------------------------

class ExperimentORM(Base):
    __tablename__ = "experiments"

    name: Mapped[str] = mapped_column(String(512), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    agent_version_id: Mapped[str] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    suite_id: Mapped[str] = mapped_column(ForeignKey("test_suites.id"), index=True)
    fault_plan_id: Mapped[str | None] = mapped_column(ForeignKey("fault_plans.id"), nullable=True)

    repeat_count: Mapped[int] = mapped_column(Integer, default=1)
    enable_mitigation: Mapped[bool] = mapped_column(Boolean, default=False)
    timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    concurrency: Mapped[int] = mapped_column(Integer, default=1)

    status: Mapped[ExperimentStatus] = mapped_column(
        Enum(ExperimentStatus), default=ExperimentStatus.DRAFT, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    baseline_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_versions.id"), nullable=True
    )
    quality_gate: Mapped[dict] = mapped_column(JSON, default=dict)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)


class RunORM(Base):
    __tablename__ = "runs"

    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True)
    run_kind: Mapped[RunKind] = mapped_column(Enum(RunKind), index=True)
    trial_no: Mapped[int] = mapped_column(Integer, default=0)

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    agent_version_id: Mapped[str] = mapped_column(ForeignKey("agent_versions.id"))

    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus), default=RunStatus.PENDING, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    thread_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    checkpoint_id: Mapped[str | None] = mapped_column(String(256), nullable=True)

    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_cost_usd: Mapped[float] = mapped_column(default=0.0)

    trajectory_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    dedup_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    metadata: Mapped[dict] = mapped_column(JSON, default=dict)


class RunEventORM(Base):
    __tablename__ = "run_events"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[EventType] = mapped_column(Enum(EventType), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    node_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    tool_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    call_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fault_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------------------
# Score / Baseline / Regression
# ---------------------------------------------------------------------------

class ScoreORM(Base):
    __tablename__ = "scores"

    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True)
    metric: Mapped[str] = mapped_column(String(128))
    score: Mapped[float | None] = mapped_column(nullable=True)
    passed: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge: Mapped[str] = mapped_column(String(32), default="deterministic")
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class BaselineORM(Base):
    __tablename__ = "baselines"

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    agent_version_id: Mapped[str] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    suite_id: Mapped[str] = mapped_column(ForeignKey("test_suites.id"), index=True)
    fault_plan_id: Mapped[str | None] = mapped_column(ForeignKey("fault_plans.id"), nullable=True)

    pass_rate: Mapped[float] = mapped_column(default=0.0)
    fault_recovery_rate: Mapped[float] = mapped_column(default=0.0)
    fault_propagation_rate: Mapped[float] = mapped_column(default=0.0)
    flaky_rate: Mapped[float] = mapped_column(default=0.0)
    p95_duration_ms: Mapped[int] = mapped_column(default=0)
    avg_cost_usd: Mapped[float] = mapped_column(default=0.0)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)


class RegressionReportORM(Base):
    __tablename__ = "regression_reports"

    baseline_id: Mapped[str] = mapped_column(ForeignKey("baselines.id"), index=True)
    candidate_experiment_id: Mapped[str] = mapped_column(ForeignKey("experiments.id"), index=True)

    overall_status: Mapped[RegressionStatus] = mapped_column(
        Enum(RegressionStatus), default=RegressionStatus.UNCHANGED
    )
    gate_passed: Mapped[bool] = mapped_column(Boolean, default=True)
    gate_failures: Mapped[list[str]] = mapped_column(JSON, default=list)
    metrics_diff: Mapped[dict] = mapped_column(JSON, default=dict)
    per_case: Mapped[list[dict]] = mapped_column(JSON, default=list)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

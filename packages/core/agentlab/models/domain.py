"""Pydantic domain models shared across AgentLab.

These models are deliberately framework-agnostic — they describe the business
concepts (Agent, TestSuite, Experiment, Run, FaultPlan, Score, …) without
any dependency on SQLAlchemy, FastAPI, or LangGraph.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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


def _now_iso() -> datetime:
    """Return current UTC time."""
    return datetime.now(timezone.utc)


def _uuid4() -> str:
    """Generate a string UUID."""
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------

class AgentLabModel(BaseModel):
    """Base for all AgentLab domain models — strict by default."""

    model_config = ConfigDict(
        extra="forbid",
        use_enum_values=False,
        populate_by_name=True,
    )


class TimestampedModel(AgentLabModel):
    """Model that tracks creation and update timestamps."""

    created_at: datetime = Field(default_factory=_now_iso)
    updated_at: datetime = Field(default_factory=_now_iso)


# ---------------------------------------------------------------------------
# Agent & Version
# ---------------------------------------------------------------------------

class Agent(TimestampedModel):
    """A registered agent that can be versioned and experimented on."""

    id: str = Field(default_factory=_uuid4)
    name: str
    description: str | None = None
    adapter_type: AgentAdapterType = AgentAdapterType.LANGGRAPH
    config_ref: str | None = None  # reference to external config (path, key, …)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentVersion(TimestampedModel):
    """Snapshot of an agent at a particular point in time."""

    id: str = Field(default_factory=_uuid4)
    agent_id: str
    version_tag: str          # e.g. "v1.2.0", "commit-abc123"
    git_commit: str | None = None
    graph_config: dict[str, Any] = Field(default_factory=dict)
    prompt_version: str | None = None
    model_version: str | None = None
    changelog: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Test Suite & Cases
# ---------------------------------------------------------------------------

class TestCaseExpected(AgentLabModel):
    """Expected outcomes for a test case.

    Reference: langwatch/scenario ``scenario.py`` — test DSL of
    ``input + expected_output + expected_trajectory``;
    langchain-ai/agentevals — trajectory match modes (exact/subset/superset).
    """

    final_status: RunStatus | None = None
    expected_tools: list[str] = Field(default_factory=list)
    expected_tool_order: bool = False
    # Reference: agentevals TrajectoryMatchEvaluator — exact / subset / superset / contains
    trajectory_match_mode: str = "subset"
    forbidden_tools: list[str] = Field(default_factory=list)
    forbidden_conclusions: list[str] = Field(default_factory=list)
    min_steps: int | None = None
    max_steps: int | None = None
    assertions: list[dict[str, Any]] = Field(default_factory=list)  # deterministic rules


class TestCase(TimestampedModel):
    """A single input → expected behaviour pair."""

    id: str = Field(default_factory=_uuid4)
    suite_id: str
    title: str
    description: str | None = None
    input: dict[str, Any] | str            # user input / initial state
    expected: TestCaseExpected = Field(default_factory=TestCaseExpected)
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TestSuite(TimestampedModel):
    """A collection of test cases that can be run as a group."""

    id: str = Field(default_factory=_uuid4)
    name: str
    description: str | None = None
    version_tag: str = "v1"
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Fault Plan
# ---------------------------------------------------------------------------

class FaultTarget(AgentLabModel):
    """Which node/tool/call a fault is aimed at."""

    node: str | None = None          # LangGraph node name
    tool: str | None = None          # tool name (for tool-layer faults)
    model: str | None = None         # model identifier (for model-layer faults)
    index: str | None = None         # retrieval index name (for retrieval-layer faults)
    call_index: int | None = None    # None = match any call; N = only the Nth matching call (0-based)
    thread_id: str | None = None     # restrict to a specific run/session


class FaultSpec(AgentLabModel):
    """One individual fault within a plan (the ``action`` in Chaos-Toolkit terms).

    Reference: AgentCheck ``agentcheck/fault_injection.py`` — JSON shape
    ``layer + target + type + times``; parameter conventions follow
    AgentCheck (``delay_ms``, ``status_code``) and Toxiproxy (``jitter_ms``).
    """

    id: str = Field(default_factory=_uuid4)
    layer: FaultLayer
    type: FaultType
    target: FaultTarget
    # Parameters
    delay_ms: int | None = None           # for timeouts / artificial delays
    jitter_ms: int | None = None          # ± jitter around delay (Toxiproxy style)
    status_code: int | None = None        # for TOOL_HTTP_ERROR
    error_message: str | None = None      # injected exception text
    invalid_output_schema: dict[str, Any] | None = None  # for MODEL_INVALID_OUTPUT
    empty_result_probability: float | None = None
    times: int = 1                         # how many matching calls to hit


class FaultPlan(TimestampedModel):
    """A full fault plan — ordered list of faults.

    Reference: chaostoolkit/chaostoolkit ``experiment.py`` — structure of
    ``steady-state hypothesis + action + probe``.  AgentLab maps:
        * ``faults``  ← the ``action`` (inject faults)
        * ``hypothesis`` ← expected post-fault steady state
        * ``probes``   ← verifications run after injection to validate recovery
    """

    id: str = Field(default_factory=_uuid4)
    name: str
    description: str | None = None
    version: int = 1
    faults: list[FaultSpec] = Field(default_factory=list)
    # Chaos-Toolkit-inspired steady-state & probes
    hypothesis: dict[str, Any] | None = None   # expected state after fault
    probes: list[dict[str, Any]] = Field(default_factory=list)  # post-injection checks
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Experiment
# ---------------------------------------------------------------------------

class Experiment(TimestampedModel):
    """A runnable experiment definition (multi-case × multi-run-kind)."""

    id: str = Field(default_factory=_uuid4)
    name: str
    description: str | None = None

    agent_id: str
    agent_version_id: str

    suite_id: str
    fault_plan_id: str | None = None   # None = Clean-only

    repeat_count: int = 1             # number of trial repetitions
    enable_mitigation: bool = False    # produce a MITIGATED run kind

    # Execution parameters
    timeout_seconds: int | None = None
    concurrency: int = 1

    # Lifecycle
    status: ExperimentStatus = ExperimentStatus.DRAFT
    error_message: str | None = None

    # Quality gate / CI (optional)
    baseline_version_id: str | None = None  # for regression detection
    quality_gate: dict[str, Any] = Field(default_factory=dict)

    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Run & RunEvent
# ---------------------------------------------------------------------------

class RunEvent(AgentLabModel):
    """A single event captured during a run."""

    id: str = Field(default_factory=_uuid4)
    run_id: str
    event_type: EventType
    timestamp: datetime = Field(default_factory=_now_iso)

    # Payloads vary by event type — use JSONB
    payload: dict[str, Any] = Field(default_factory=dict)

    # Optional correlation
    node_name: str | None = None
    tool_name: str | None = None
    call_index: int | None = None
    fault_id: str | None = None


class Run(TimestampedModel):
    """A single execution of a test case for one agent version."""

    id: str = Field(default_factory=_uuid4)
    experiment_id: str
    case_id: str
    run_kind: RunKind
    trial_no: int = 0            # 0 for single-run experiments

    # Link to agent version snapshot
    agent_id: str
    agent_version_id: str

    # Execution
    status: RunStatus = RunStatus.PENDING
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None

    # LangGraph
    thread_id: str | None = None
    checkpoint_id: str | None = None   # checkpoint the run started from (for replay/fork)

    # Recorded metrics
    input_tokens: int = 0
    output_tokens: int = 0
    total_cost_usd: float = 0.0

    # Trajectory snapshot (aggregated view)
    trajectory_summary: dict[str, Any] = Field(default_factory=dict)

    # Idempotency key
    dedup_key: str | None = None

    metadata: dict[str, Any] = Field(default_factory=dict)

    @staticmethod
    def build_dedup_key(experiment_id: str, case_id: str, run_kind: RunKind, trial_no: int) -> str:
        """Construct a deterministic idempotency key."""
        raw = f"{experiment_id}:{case_id}:{run_kind.value}:{trial_no}"
        return hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Score & Baseline
# ---------------------------------------------------------------------------

class Score(AgentLabModel):
    """One metric applied to one run."""

    id: str = Field(default_factory=_uuid4)
    run_id: str
    case_id: str
    metric: str                         # e.g. "tool_order_match", "final_status"
    score: float | None = None          # numeric score, 0..1
    passed: bool
    reason: str | None = None
    judge: Literal["deterministic", "llm", "human"] = "deterministic"
    details: dict[str, Any] = Field(default_factory=dict)


class CaseScoreAggregate(AgentLabModel):
    """Aggregated judgment for a single test case across all runs."""

    case_id: str
    run_kind: RunKind
    trials_total: int = 0
    trials_passed: int = 0
    trials_failed: int = 0
    status: ScoreStatus = ScoreStatus.FAILED
    scores: list[Score] = Field(default_factory=list)


class Baseline(TimestampedModel):
    """Captured aggregate metrics for a version — used for regression detection."""

    id: str = Field(default_factory=_uuid4)
    agent_id: str
    agent_version_id: str
    suite_id: str
    fault_plan_id: str | None = None

    # Aggregated metrics
    pass_rate: float = 0.0
    fault_recovery_rate: float = 0.0
    fault_propagation_rate: float = 0.0
    flaky_rate: float = 0.0
    p95_duration_ms: int = 0
    avg_cost_usd: float = 0.0
    summary: dict[str, Any] = Field(default_factory=dict)


class RegressionReport(AgentLabModel):
    """Result of comparing baseline vs. candidate version."""

    id: str = Field(default_factory=_uuid4)
    baseline_id: str
    candidate_experiment_id: str

    overall_status: RegressionStatus = RegressionStatus.UNCHANGED
    gate_passed: bool = True
    gate_failures: list[str] = Field(default_factory=list)

    metrics_diff: dict[str, Any] = Field(default_factory=dict)
    per_case: list[dict[str, Any]] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=_now_iso)

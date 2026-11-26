"""Enumerations and constants shared across AgentLab."""

from __future__ import annotations

from enum import Enum


# ---------------------------------------------------------------------------
# Agent framework adapters
# ---------------------------------------------------------------------------

class AgentAdapterType(str, Enum):
    """Supported agent runtime adapters."""

    LANGGRAPH = "langgraph"
    HTTP = "http"  # future
    MCP = "mcp"    # future


# ---------------------------------------------------------------------------
# Experiment lifecycle
# ---------------------------------------------------------------------------

class ExperimentStatus(str, Enum):
    """High-level experiment state machine."""

    DRAFT = "draft"
    QUEUED = "queued"
    RUNNING = "running"
    EVALUATING = "evaluating"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RunKind(str, Enum):
    """Three comparison runs produced by every experiment."""

    CLEAN = "clean"           # baseline, no faults injected
    FAULTED = "faulted"       # faults injected, no mitigation
    MITIGATED = "mitigated"   # faults + recovery strategies enabled


class RunStatus(str, Enum):
    """Status of a single run within an experiment."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


# ---------------------------------------------------------------------------
# Fault injection
# ---------------------------------------------------------------------------

class FaultLayer(str, Enum):
    """Where the fault is injected."""

    MODEL = "model"
    TOOL = "tool"
    RETRIEVAL = "retrieval"  # future


class FaultType(str, Enum):
    """First-class fault types supported by AgentLab.

    Reference: AgentCheck ``agentcheck/fault_injection.py`` (12 fault types)
    + Toxiproxy ``proxies.go`` (latency with jitter, bandwidth, timeout, down).

    Model layer (4): timeout, rate_limit, connection_error, invalid_output.
    Tool  layer (5): timeout, http_error, empty_result, bad_fields, delay.
    Retrieval (4, phase 2): empty, wrong, duplicate, stale.
    """

    # Model layer
    MODEL_TIMEOUT = "timeout"
    MODEL_RATE_LIMIT = "rate_limit"
    MODEL_CONNECTION_ERROR = "connection_error"
    MODEL_INVALID_OUTPUT = "invalid_output"

    # Tool layer
    TOOL_TIMEOUT = "timeout"
    TOOL_HTTP_ERROR = "http_error"
    TOOL_EMPTY_RESULT = "empty_result"
    TOOL_BAD_FIELDS = "bad_fields"
    TOOL_DELAY = "delay"

    # Retrieval (future)
    RETRIEVAL_EMPTY = "empty"
    RETRIEVAL_WRONG = "wrong"
    RETRIEVAL_DUPLICATE = "duplicate"
    RETRIEVAL_STALE = "stale"


class TrajectoryMatchMode(str, Enum):
    """Tool-trajectory matching modes for deterministic scoring.

    Reference: langchain-ai/agentevals ``TrajectoryMatchEvaluator`` —
    supports exact / subset / superset match semantics.
    """

    EXACT = "exact"          # tool sequence must match exactly
    SUBSET = "subset"        # expected tools must appear (any order)
    SUPERSET = "superset"    # actual tools must contain all expected ones + order
    CONTAINS = "contains"    # expected subsequence appears in actual


# ---------------------------------------------------------------------------
# Event types captured during a run
# ---------------------------------------------------------------------------

class EventType(str, Enum):
    """Kinds of events written to run_events."""

    NODE_START = "node_start"
    NODE_END = "node_end"
    MODEL_REQUEST = "model_request"
    MODEL_RESPONSE = "model_response"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    FAULT_INJECTED = "fault_injected"
    FAULT_HIT = "fault_hit"
    FAULT_MISSED = "fault_missed"
    EXCEPTION = "exception"
    CHECKPOINT = "checkpoint"
    RUN_COMPLETE = "run_complete"


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

class ScoreStatus(str, Enum):
    """Final judgment of a test case."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    FLAKY = "flaky"


class RegressionStatus(str, Enum):
    """Comparison between baseline and candidate versions."""

    IMPROVED = "improved"
    UNCHANGED = "unchanged"
    REGRESSED = "regressed"
    NEW_FAILURE = "new_failure"


# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

MAX_CALL_INDEX = 9999          # upper bound for call_index in fault targets
MAX_REPEAT_COUNT = 50          # safety cap for repeated experiment runs
DEFAULT_TIMEOUT_SECONDS = 120  # per-run timeout

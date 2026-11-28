"""Spawn-mode fault injection tests (路线 V — FAULTED / MITIGATED across the
subprocess boundary).

The fault runtime (``agentlab_runner.faults``) is zero-dependency, so its
decision logic is unit-tested directly.  End-to-end behaviour runs through
``spawn_runner`` with a langchain-based demo graph
(``examples.phase0.fault_demo_agent``) that looks like a real, AgentLab-
unaware target: standard ``@tool`` + ``BaseChatModel.ainvoke`` calls only.
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

import pytest

from agentlab_runner.faults import FaultRuntime, parse_fault_plan

_AGENTLAB_ROOT = _Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# Unit: plan parsing
# ---------------------------------------------------------------------------


def test_parse_fault_plan_accepts_valid_plan() -> None:
    faults = parse_fault_plan({
        "version": 1,
        "faults": [
            {"id": "f1", "layer": "tool", "type": "empty_result",
             "target": {"tool": "fake_search"}, "times": 1},
            {"id": "f2", "layer": "model", "type": "rate_limit",
             "target": {}, "times": 1},
        ],
    })
    assert len(faults) == 2


@pytest.mark.parametrize("raw,message", [
    ({"faults": "nope"}, "faults' list"),
    ({"faults": ["not-a-dict"]}, "must be an object"),
    ({"faults": [{"layer": "weird", "type": "empty_result", "target": {}}]}, "layer invalid"),
    ({"faults": [{"layer": "tool", "type": "nope", "target": {}}]}, "type invalid"),
    ({"faults": [{"layer": "tool", "type": "empty_result", "target": "x"}]}, "target"),
])
def test_parse_fault_plan_rejects_invalid(raw: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_fault_plan(raw)


# ---------------------------------------------------------------------------
# Unit: FaultRuntime decision semantics (mirrors FaultInjectionEngine)
# ---------------------------------------------------------------------------


def _plan(spec: dict) -> FaultRuntime:
    return FaultRuntime([spec], run_kind="FAULTED", thread_id="t1")


def test_runtime_matches_by_tool_name() -> None:
    rt = _plan({"id": "f", "layer": "tool", "type": "empty_result",
                "target": {"tool": "fake_search"}})
    assert rt.decide("tool", "fake_search") is not None
    assert rt.decide("tool", "other_tool") is None


def test_runtime_times_limit_fires_once() -> None:
    rt = _plan({"id": "f", "layer": "tool", "type": "empty_result",
                "target": {"tool": "t"}})
    assert rt.decide("tool", "t") is not None
    assert rt.decide("tool", "t") is None  # times=1 exhausted
    assert rt.total_injected == 1


def test_runtime_call_index_targets_nth_call() -> None:
    rt = _plan({"id": "f", "layer": "tool", "type": "empty_result",
                "target": {"tool": "t", "call_index": 1}})
    assert rt.decide("tool", "t") is None   # call 0 — not targeted
    assert rt.decide("tool", "t") is not None  # call 1 — fires
    assert rt.decide("tool", "t") is None   # times=1 exhausted


def test_runtime_node_filter_never_matches_in_spawn_mode() -> None:
    # node is not observable from outside the graph — documented limitation.
    rt = _plan({"id": "f", "layer": "tool", "type": "empty_result",
                "target": {"node": "research", "tool": "t"}})
    assert rt.decide("tool", "t") is None


def test_runtime_thread_filter_blocks_other_threads() -> None:
    rt = FaultRuntime(
        [{"id": "f", "layer": "tool", "type": "empty_result",
          "target": {"tool": "t", "thread_id": "other"}}],
        run_kind="FAULTED", thread_id="t1",
    )
    assert rt.decide("tool", "t") is None


def test_runtime_hit_event_shape() -> None:
    rt = _plan({"id": "f1", "layer": "tool", "type": "empty_result",
                "target": {"tool": "t"}})
    decision = rt.decide("tool", "t")
    event = rt.hit_event(decision, "tool", "t")
    assert event["event_type"] == "fault_hit"
    assert event["fault_id"] == "f1"
    assert event["layer"] == "tool"
    assert event["target"] == "t"
    assert event["run_kind"] == "FAULTED"


# ---------------------------------------------------------------------------
# Unit: patch install/uninstall restores originals
# ---------------------------------------------------------------------------


def test_fault_patches_install_and_uninstall() -> None:
    from langchain_core.language_models import BaseChatModel
    from langchain_core.tools import BaseTool

    from agentlab_runner.faults import install_fault_patches

    orig_model = BaseChatModel.ainvoke
    orig_tool = BaseTool.ainvoke
    events: list = []
    rt = FaultRuntime([], run_kind="FAULTED", thread_id=None)
    uninstall = install_fault_patches(rt, events)
    try:
        assert BaseChatModel.ainvoke is not orig_model
        assert BaseTool.ainvoke is not orig_tool
    finally:
        uninstall()
    assert BaseChatModel.ainvoke is orig_model
    assert BaseTool.ainvoke is orig_tool


# ---------------------------------------------------------------------------
# End-to-end: FAULTED / MITIGATED through spawn_runner (subprocess)
# ---------------------------------------------------------------------------


def _fault_runtime() -> "object":
    from apps.worker.agentlab_worker.executor import RuntimeSpec

    return RuntimeSpec(
        venv_python=sys.executable,  # AgentLab venv as the fake target venv
        cwd=str(_AGENTLAB_ROOT),
        timeout=30,
    )


@pytest.mark.slow
def test_spawn_faulted_tool_empty_result() -> None:
    """TOOL empty_result injected externally → graph completes with degraded
    pois and a fault_hit audit event in the returned trajectory."""
    from apps.worker.agentlab_worker.executor import spawn_runner

    result = spawn_runner(
        runtime=_fault_runtime(),
        factory_path="examples.phase0.fault_demo_agent:build_graph",
        kwargs={},
        case_input={"query": "fault-me"},
        run_kind="FAULTED",
        run_id="spawn-faulted-1",
        agent_version_id="v",
        fault_plan={
            "version": 1,
            "faults": [{
                "id": "f-empty", "layer": "tool", "type": "empty_result",
                "target": {"tool": "fake_search"}, "times": 1,
            }],
        },
    )

    fs = result["final_state"]
    assert fs["pois"] == [""]  # empty string result split → single empty item
    assert any(e.get("event_type") == "fault_hit" for e in result["trajectory"])
    assert result["fault_summary"]["faults_injected"] == 1
    assert result["fault_summary"]["propagated"] is False


@pytest.mark.slow
def test_spawn_mitigated_model_rate_limit_recovers() -> None:
    """MODEL rate_limit injected externally → FAULTED would propagate, but
    MITIGATED retries once and the graph completes (recovered=True)."""
    from apps.worker.agentlab_worker.executor import spawn_runner

    result = spawn_runner(
        runtime=_fault_runtime(),
        factory_path="examples.phase0.fault_demo_agent:build_graph",
        kwargs={},
        case_input={"query": "retry-me"},
        run_kind="MITIGATED",
        run_id="spawn-mitigated-1",
        agent_version_id="v",
        fault_plan={
            "version": 1,
            "faults": [{
                "id": "f-429", "layer": "model", "type": "rate_limit",
                "target": {"model": "FakeListChatModel"}, "times": 1,
            }],
        },
    )

    fs = result["final_state"]
    # The injected failure happens BEFORE the real call, so no fake response
    # is consumed by the failed attempt — the retry gets response[0].  The
    # recovery itself is proven by the fault_error + recovery_retry events.
    assert fs["answer"] == "answer-0: no retry happened"
    events = result["trajectory"]
    assert any(e.get("event_type") == "fault_error" for e in events)
    assert any(e.get("event_type") == "recovery_retry" for e in events)
    summary = result["fault_summary"]
    assert summary["faults_injected"] == 1
    assert summary["recovered"] is True
    assert summary["propagated"] is False


@pytest.mark.slow
def test_spawn_faulted_model_rate_limit_propagates() -> None:
    """FAULTED (no mitigation) → injected error propagates → the runner reports
    failure and spawn_runner raises with the real cause."""
    from apps.worker.agentlab_worker.executor import GraphLoadError, spawn_runner

    with pytest.raises(GraphLoadError, match="Rate limit exceeded"):
        spawn_runner(
            runtime=_fault_runtime(),
            factory_path="examples.phase0.fault_demo_agent:build_graph",
            kwargs={},
            case_input={"query": "propagate-me"},
            run_kind="FAULTED",
            run_id="spawn-faulted-429",
            agent_version_id="v",
            fault_plan={
                "version": 1,
                "faults": [{
                    "id": "f-429", "layer": "model", "type": "rate_limit",
                    "target": {"model": "FakeListChatModel"}, "times": 1,
                }],
            },
        )


def test_spawn_faulted_without_plan_rejected_by_runner() -> None:
    """run_kind=FAULTED with no fault plan → runner emits FaultPlanError blob."""
    from apps.worker.agentlab_worker.executor import GraphLoadError, spawn_runner

    with pytest.raises(GraphLoadError, match="non-empty fault plan"):
        spawn_runner(
            runtime=_fault_runtime(),
            factory_path="examples.phase0.fault_demo_agent:build_graph",
            kwargs={},
            case_input={"query": "x"},
            run_kind="FAULTED",
            run_id="spawn-no-plan",
            agent_version_id="v",
        )


def test_spawn_input_validation_fail_fast() -> None:
    """case_input keys outside the graph schema → runner rejects before astream.

    Regression guard for the silent-input trap: a graph that reads
    ``messages`` would otherwise greet instead of answering ``{"query": ...}``,
    burning an entire experiment on useless runs.
    """
    from apps.worker.agentlab_worker.executor import GraphLoadError, spawn_runner

    with pytest.raises(GraphLoadError, match="InputValidationError") as excinfo:
        spawn_runner(
            runtime=_fault_runtime(),
            factory_path="examples.phase0.fault_demo_agent:build_graph",
            kwargs={},
            # FaultDemoState has query/pois/answer/trace — "user_input" is unknown.
            case_input={"user_input": "hello"},
            run_kind="CLEAN",
            run_id="spawn-bad-input",
            agent_version_id="v",
        )
    # The error message must tell the caller what the graph *does* accept.
    assert "query" in str(excinfo.value)

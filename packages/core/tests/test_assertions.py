"""Unit tests for the deterministic assertions rule engine.

Pure in-memory tests — no database, no worker.  Every assertion type is
covered for both outcomes plus malformed rules (which must fail, never raise).
"""

from __future__ import annotations

from typing import Any

from agentlab.enums import EventType, RunKind
from agentlab.models.domain import Run, RunEvent
from agentlab.models.domain import TestCase as DomainTestCase
from agentlab.models.domain import TestCaseExpected as CaseExpected
from agentlab.scoring.deterministic import DeterministicScorer


def _run(
    *,
    duration_ms: int | None = None,
    summary: dict[str, Any] | None = None,
) -> Run:
    return Run(
        experiment_id="exp",
        case_id="case",
        run_kind=RunKind.FAULTED,
        agent_id="agent",
        agent_version_id="version",
        duration_ms=duration_ms,
        trajectory_summary=summary or {},
    )


def _case(assertions: list[dict[str, Any]]) -> DomainTestCase:
    return DomainTestCase(
        suite_id="suite",
        title="assertion-case",
        input={"query": "hangzhou"},
        expected=CaseExpected(assertions=assertions),
    )


def _event(
    event_type: str,
    *,
    node_name: str | None = None,
    tool_name: str | None = None,
) -> RunEvent:
    return RunEvent(
        run_id="run",
        event_type=EventType(event_type),
        node_name=node_name,
        tool_name=tool_name,
    )


def _score(
    assertions: list[dict[str, Any]],
    *,
    run: Run | None = None,
    events: list[RunEvent] | None = None,
):
    return DeterministicScorer._check_assertions(
        run or _run(), _case(assertions), events or []
    )


# ---------------------------------------------------------------------------
# Baseline behaviour
# ---------------------------------------------------------------------------

def test_no_assertions_keeps_passing_default() -> None:
    score = _score([])
    assert score.metric == "assertions"
    assert score.passed is True
    assert score.reason == "no assertions configured"
    assert score.details == {}


# ---------------------------------------------------------------------------
# 1. tool_called
# ---------------------------------------------------------------------------

def test_tool_called_pass_and_fail() -> None:
    events = [
        _event("tool_call", tool_name="search_pois"),
        _event("tool_call", tool_name="search_pois"),
        _event("tool_call", tool_name="lookup_documents"),
    ]
    passed = _score(
        [{"type": "tool_called", "tool": "search_pois", "min_calls": 2}], events=events
    )
    assert passed.passed is True
    assert passed.details["total"] == 1

    failed = _score(
        [{"type": "tool_called", "tool": "search_pois", "min_calls": 3}], events=events
    )
    assert failed.passed is False
    assert "失败：tool_called(search_pois)" in failed.reason
    assert failed.details["results"][0]["passed"] is False


def test_tool_called_defaults_to_one_call() -> None:
    score = _score(
        [{"type": "tool_called", "tool": "search_pois"}],
        events=[_event("tool_call", tool_name="search_pois")],
    )
    assert score.passed is True


# ---------------------------------------------------------------------------
# 2. node_visited
# ---------------------------------------------------------------------------

def test_node_visited_pass_and_fail() -> None:
    events = [
        _event("node_end", node_name="research"),
        _event("node_end", node_name="research"),
        _event("node_end", node_name="summary"),
    ]
    ok = _score([{"type": "node_visited", "node": "research", "min_count": 2}], events=events)
    assert ok.passed is True

    bad = _score([{"type": "node_visited", "node": "research", "min_count": 3}], events=events)
    assert bad.passed is False
    assert "node_visited(research)" in bad.reason


# ---------------------------------------------------------------------------
# 3. event_count
# ---------------------------------------------------------------------------

def test_event_count_range() -> None:
    events = [_event("fault_hit"), _event("fault_hit")]
    inside = _score([{"type": "event_count", "event_type": "fault_hit", "min": 1, "max": 2}], events=events)
    assert inside.passed is True

    below = _score([{"type": "event_count", "event_type": "fault_hit", "min": 3}], events=events)
    assert below.passed is False

    above = _score([{"type": "event_count", "event_type": "fault_hit", "max": 1}], events=events)
    assert above.passed is False


# ---------------------------------------------------------------------------
# 4. max_duration_ms
# ---------------------------------------------------------------------------

def test_max_duration_ms_pass_fail_and_unknown() -> None:
    assert _score([{"type": "max_duration_ms", "value": 5000}], run=_run(duration_ms=1200)).passed
    assert not _score([{"type": "max_duration_ms", "value": 500}], run=_run(duration_ms=1200)).passed

    unknown = _score([{"type": "max_duration_ms", "value": 5000}], run=_run(duration_ms=None))
    assert unknown.passed is False
    assert "未知" in unknown.details["results"][0]["reason"]


# ---------------------------------------------------------------------------
# 5. no_exception
# ---------------------------------------------------------------------------

def test_no_exception() -> None:
    assert _score([{"type": "no_exception"}], events=[_event("tool_call")]).passed
    failed = _score([{"type": "no_exception"}], events=[_event("exception")])
    assert failed.passed is False
    assert "no_exception" in failed.reason


# ---------------------------------------------------------------------------
# 6. fault_recovered
# ---------------------------------------------------------------------------

def test_fault_recovered_pass_and_fail() -> None:
    recovered = _run(summary={"fault_injection": {"recovered": True, "propagated": False}})
    assert _score([{"type": "fault_recovered", "expected": True}], run=recovered).passed

    propagated = _run(summary={"fault_injection": {"recovered": False, "propagated": True}})
    assert not _score([{"type": "fault_recovered", "expected": True}], run=propagated).passed
    assert _score([{"type": "fault_recovered", "expected": False}], run=propagated).passed


def test_fault_recovered_missing_info_fails() -> None:
    score = _score([{"type": "fault_recovered", "expected": True}], run=_run(summary={}))
    assert score.passed is False
    assert "缺少故障恢复信息" in score.details["results"][0]["reason"]


# ---------------------------------------------------------------------------
# 7/8. state_equals / state_contains
# ---------------------------------------------------------------------------

def test_state_equals_deep_compare() -> None:
    run = _run(summary={"final_state": {"summary": "杭州三日游", "tags": ["a", "b"]}})
    assert _score([{"type": "state_equals", "path": "summary", "value": "杭州三日游"}], run=run).passed
    assert _score([{"type": "state_equals", "path": "tags", "value": ["a", "b"]}], run=run).passed
    assert not _score([{"type": "state_equals", "path": "summary", "value": "上海"}], run=run).passed


def test_state_equals_missing_path_fails() -> None:
    run = _run(summary={"final_state": {"summary": "杭州"}})
    score = _score([{"type": "state_equals", "path": "missing", "value": "x"}], run=run)
    assert score.passed is False
    assert "不存在路径 missing" in score.details["results"][0]["reason"]

    no_state = _score([{"type": "state_equals", "path": "summary", "value": "x"}], run=_run(summary={}))
    assert no_state.passed is False


def test_state_contains() -> None:
    run = _run(summary={"final_state": {"summary": "推荐杭州西湖"}})
    assert _score([{"type": "state_contains", "path": "summary", "value": "杭州"}], run=run).passed
    assert not _score([{"type": "state_contains", "path": "summary", "value": "北京"}], run=run).passed


def test_state_contains_non_dict_nested_path() -> None:
    run = _run(summary={"final_state": {"summary": "杭州"}})
    score = _score([{"type": "state_contains", "path": "summary.length", "value": "2"}], run=run)
    assert score.passed is False


# ---------------------------------------------------------------------------
# Malformed rules → failure, never an exception
# ---------------------------------------------------------------------------

def test_unknown_type_fails_without_raising() -> None:
    score = _score([{"type": "totally_unknown", "value": 1}])
    assert score.passed is False
    assert "未知断言类型" in score.details["results"][0]["reason"]
    assert score.details["results"][0]["type"] == "totally_unknown"


def test_missing_required_field_fails() -> None:
    score = _score([{"type": "tool_called"}])
    assert score.passed is False
    assert "tool" in score.details["results"][0]["reason"]

    no_type = _score([{"tool": "search_pois"}])
    assert no_type.passed is False
    assert no_type.details["results"][0]["type"] == "unknown"


def test_invalid_field_types_fail() -> None:
    score = _score([{"type": "tool_called", "tool": "search_pois", "min_calls": "many"}])
    assert score.passed is False
    assert "min_calls" in score.details["results"][0]["reason"]

    bad_duration = _score([{"type": "max_duration_ms", "value": "fast"}], run=_run(duration_ms=1))
    assert bad_duration.passed is False

    bad_recovered = _score([{"type": "fault_recovered", "expected": "yes"}])
    assert bad_recovered.passed is False


def test_non_dict_assertion_fails() -> None:
    from agentlab.scoring.deterministic import _evaluate_assertion

    passed, reason = _evaluate_assertion("tool_called", _run(), [])  # type: ignore[arg-type]
    assert passed is False
    assert "JSON 对象" in reason


# ---------------------------------------------------------------------------
# Aggregate reason + details shape
# ---------------------------------------------------------------------------

def test_summary_reason_and_details_shape() -> None:
    events = [
        _event("tool_call", tool_name="search_pois"),
        _event("node_end", node_name="research"),
        _event("fault_hit"),
    ]
    run = _run(duration_ms=100, summary={"final_state": {"summary": "杭州"}})
    assertions = [
        {"type": "tool_called", "tool": "search_pois"},          # pass
        {"type": "node_visited", "node": "research"},            # pass
        {"type": "event_count", "event_type": "fault_hit"},      # pass
        {"type": "max_duration_ms", "value": 50},                # fail
        {"type": "state_equals", "path": "summary", "value": "上海"},  # fail
    ]
    score = _score(assertions, run=run, events=events)

    assert score.passed is False
    assert score.details["total"] == 5
    assert score.details["passed"] == 3
    assert score.reason.startswith("3/5 断言通过；失败：")
    assert "max_duration_ms(50)" in score.reason
    assert "state_equals(summary)" in score.reason
    for index, result in enumerate(score.details["results"]):
        assert result["index"] == index
        assert set(result) == {"index", "type", "passed", "reason"}

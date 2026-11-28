"""Scoring engine — deterministic rule-based evaluators.

References:
    * langchain-ai/agentevals ``langchain/evals/trajectory/deterministic.py``
      — ``TrajectoryMatchEvaluator`` with ``exact`` / ``subset`` / ``superset``
      match modes.  AgentLab's tool-trajectory check implements the same four
      modes (plus ``contains`` as a subsequence variant).
    * AgentCheck ``agentcheck/pass_fail.py`` — deterministic checks for
      "did the agent retry / fall back / fail recoverably".
    * confident-ai/deepeval — metric definitions (see ``scoring/metrics.py``).

Phase 0 / Phase 1 deliverable: deterministic checks only.
LLM-Judge scoring comes in phase 2 and plugs in via :mod:`scoring.llm_judge`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from agentlab.enums import RunKind, RunStatus, ScoreStatus, TrajectoryMatchMode
from agentlab.models.domain import Run, RunEvent, Score, TestCase


# ---------------------------------------------------------------------------
# Trajectory matching (agentevals TrajectoryMatchEvaluator semantics)
# ---------------------------------------------------------------------------

def match_trajectory(
    expected: list[str],
    actual: list[str],
    mode: TrajectoryMatchMode | str = TrajectoryMatchMode.SUBSET,
) -> bool:
    """Compare expected vs actual tool-call sequences under ``mode``.

    Modes (mirrors agentevals):
        * EXACT     — ``actual == expected`` element-wise.
        * SUBSET    — every expected tool appears somewhere in actual (any order).
        * SUPERSET  — ``actual`` starts with ``expected`` (expected is a prefix).
        * CONTAINS  — ``expected`` is a subsequence of ``actual`` (order preserved,
                      gaps allowed).
    """
    m = TrajectoryMatchMode(mode) if isinstance(mode, str) else mode

    if m == TrajectoryMatchMode.EXACT:
        return actual == expected
    if m == TrajectoryMatchMode.SUBSET:
        return set(expected).issubset(set(actual))
    if m == TrajectoryMatchMode.SUPERSET:
        return actual[: len(expected)] == expected
    if m == TrajectoryMatchMode.CONTAINS:
        # expected is a subsequence of actual
        it = iter(actual)
        return all(any(t == e for t in it) for e in expected)
    return False


# ---------------------------------------------------------------------------
# Public result
# ---------------------------------------------------------------------------

@dataclass
class CaseScoreResult:
    """Aggregate judgment for a single (case, run_kind, trial) combination."""

    run_id: str
    case_id: str
    run_status: RunStatus
    scores: list[Score]
    overall_status: ScoreStatus

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "case_id": self.case_id,
            "run_status": self.run_status.value,
            "overall_status": self.overall_status.value,
            "scores": [s.model_dump() for s in self.scores],
        }


# ---------------------------------------------------------------------------
# Deterministic scoring
# ---------------------------------------------------------------------------

class DeterministicScorer:
    """Runs a battery of rule-based checks against a single run's events."""

    def score(self, run: Run, case: TestCase, events: list[RunEvent]) -> CaseScoreResult:
        scores: list[Score] = []

        scores.append(self._check_final_status(run, case))
        scores.append(self._check_tool_invocation(run, case, events))
        scores.append(self._check_forbidden_tools(run, case, events))
        scores.append(self._check_step_count(run, case, events))
        scores.append(self._check_assertions(run, case, events))
        fault_score = self._check_fault_behaviour(run)
        if fault_score is not None:
            scores.append(fault_score)

        all_passed = all(s.passed for s in scores)
        overall = ScoreStatus.PASSED if all_passed else ScoreStatus.FAILED

        return CaseScoreResult(
            run_id=run.id,
            case_id=case.id,
            run_status=run.status,
            scores=scores,
            overall_status=overall,
        )

    # ------------------------------------------------------------------
    # Individual checks
    # ------------------------------------------------------------------

    @staticmethod
    def _check_final_status(run: Run, case: TestCase) -> Score:
        expected = case.expected.final_status
        if expected is None:
            return Score(
                run_id=run.id, case_id=case.id, metric="final_status",
                passed=True, reason="no expected final_status configured",
            )
        passed = run.status == expected
        return Score(
            run_id=run.id, case_id=case.id, metric="final_status",
            passed=passed,
            reason=f"expected {expected.value}, got {run.status.value}",
            judge="deterministic",
        )

    @staticmethod
    def _check_tool_invocation(run: Run, case: TestCase, events: list[RunEvent]) -> Score:
        expected_tools = case.expected.expected_tools
        if not expected_tools:
            return Score(
                run_id=run.id, case_id=case.id, metric="expected_tools",
                passed=True, reason="no expected_tools configured",
            )
        actual_tools = [
            e.tool_name for e in events if e.event_type == "tool_call" and e.tool_name
        ]  # type: ignore[list-item]

        # Resolve match mode: explicit trajectory_match_mode wins; fall back to
        # the legacy expected_tool_order flag (True → exact, False → subset).
        mode = case.expected.trajectory_match_mode
        if not mode or mode == TrajectoryMatchMode.SUBSET.value:
            if case.expected.expected_tool_order:
                mode = TrajectoryMatchMode.EXACT.value

        passed = match_trajectory(expected_tools, actual_tools, mode)
        return Score(
            run_id=run.id, case_id=case.id, metric="expected_tools",
            passed=passed,
            reason=f"mode={mode} | expected {expected_tools}, got {actual_tools}",
            judge="deterministic",
        )

    @staticmethod
    def _check_forbidden_tools(run: Run, case: TestCase, events: list[RunEvent]) -> Score:
        forbidden = case.expected.forbidden_tools
        if not forbidden:
            return Score(
                run_id=run.id, case_id=case.id, metric="forbidden_tools",
                passed=True, reason="no forbidden_tools configured",
            )
        used = {e.tool_name for e in events if e.tool_name}
        violations = used & set(forbidden)
        passed = not violations
        return Score(
            run_id=run.id, case_id=case.id, metric="forbidden_tools",
            passed=passed,
            reason=f"forbidden tools called: {sorted(violations)}" if violations else "none",
            judge="deterministic",
        )

    @staticmethod
    def _check_step_count(run: Run, case: TestCase, events: list[RunEvent]) -> Score:
        min_steps = case.expected.min_steps
        max_steps = case.expected.max_steps
        if min_steps is None and max_steps is None:
            return Score(
                run_id=run.id, case_id=case.id, metric="step_count",
                passed=True, reason="no step range configured",
            )
        steps = sum(1 for e in events if e.event_type == "node_end")
        ok_min = min_steps is None or steps >= min_steps
        ok_max = max_steps is None or steps <= max_steps
        passed = ok_min and ok_max
        return Score(
            run_id=run.id, case_id=case.id, metric="step_count",
            passed=passed,
            reason=f"actual={steps}, min={min_steps}, max={max_steps}",
            judge="deterministic",
        )

    @staticmethod
    def _check_fault_behaviour(run: Run) -> Score | None:
        """Score fault handling for FAULTED / MITIGATED runs.

        Recovery facts are written by the worker into
        ``run.trajectory_summary["fault_injection"]`` (derived from the graph
        trace).  A fault that never fired produces no extra metric.

        * MITIGATED → ``fault_recovery``: passed when the run recovered
          (completed after the fault and did not propagate errors).
        * FAULTED   → ``fault_propagation``: passed when the fault did not
          propagate (the agent tolerated it without mitigation).
        """
        summary = run.trajectory_summary or {}
        info = summary.get("fault_injection")
        if not info:
            return None

        kind = run.run_kind
        if kind == RunKind.MITIGATED:
            metric = "fault_recovery"
            passed = bool(info.get("recovered")) and not info.get("propagated")
        elif kind == RunKind.FAULTED:
            metric = "fault_propagation"
            passed = not bool(info.get("propagated"))
        else:
            return None

        actions = info.get("recovery_actions") or []
        return Score(
            run_id=run.id,
            case_id=run.case_id,
            metric=metric,
            passed=passed,
            reason=(
                f"injected={info.get('faults_injected')} "
                f"types={info.get('fault_types')} "
                f"recovered={bool(info.get('recovered'))} "
                f"propagated={bool(info.get('propagated'))} "
                f"actions={actions}"
            ),
            judge="deterministic",
            details={"fault_injection": info},
        )

    @staticmethod
    def _check_assertions(run: Run, case: TestCase, events: list[RunEvent]) -> Score:
        """Evaluate user-provided deterministic assertion rules.

        Each assertion is a JSON object (``TestCaseExpected.assertions``)
        interpreted by :func:`_evaluate_assertion`.  Invalid rules fail their
        own assertion instead of raising, so one malformed entry never breaks
        the whole experiment score.
        """
        assertions = case.expected.assertions
        if not assertions:
            return Score(
                run_id=run.id, case_id=case.id, metric="assertions",
                passed=True, reason="no assertions configured",
            )

        results: list[dict[str, Any]] = []
        for index, assertion in enumerate(assertions):
            passed, reason = _evaluate_assertion(assertion, run, events)
            results.append({
                "index": index,
                "type": _assertion_type(assertion),
                "passed": passed,
                "reason": reason,
            })

        total = len(results)
        passed_count = sum(1 for r in results if r["passed"])
        all_passed = passed_count == total
        reason = f"{passed_count}/{total} 断言通过"
        failed_labels = [
            _assertion_label(assertion)
            for assertion, result in zip(assertions, results)
            if not result["passed"]
        ]
        if failed_labels:
            reason += "；失败：" + "；".join(failed_labels)

        return Score(
            run_id=run.id,
            case_id=case.id,
            metric="assertions",
            score=round(passed_count / total, 4),
            passed=all_passed,
            reason=reason,
            judge="deterministic",
            details={"total": total, "passed": passed_count, "results": results},
        )


# ---------------------------------------------------------------------------
# Assertion rule engine
# ---------------------------------------------------------------------------

_ALLOWED_ASSERTION_TYPES = {
    "tool_called",
    "node_visited",
    "event_count",
    "max_duration_ms",
    "no_exception",
    "fault_recovered",
    "state_equals",
    "state_contains",
    "answer_contains",
    "answer_not_contains",
}


def _enum_value(value: Any) -> Any:
    """Return the underlying value of a (str) enum, else the value itself."""
    return value.value if hasattr(value, "value") else value


def _as_int(value: Any) -> int | None:
    """Return ``value`` when it is a non-negative int (bools excluded)."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _assertion_type(assertion: Any) -> str:
    if not isinstance(assertion, dict):
        return "invalid"
    a_type = assertion.get("type")
    return a_type if isinstance(a_type, str) and a_type else "unknown"


def _assertion_label(assertion: Any) -> str:
    """Compact ``type(label)`` descriptor used in the summary reason."""
    if not isinstance(assertion, dict):
        return "invalid"
    a_type = assertion.get("type")
    if not isinstance(a_type, str) or not a_type:
        return "unknown"
    for key in ("tool", "node", "event_type", "path", "value", "expected"):
        if key in assertion:
            return f"{a_type}({assertion[key]})"
    return a_type


def _count_events(
    events: list[RunEvent],
    event_type: str,
    *,
    tool: str | None = None,
    node: str | None = None,
) -> int:
    count = 0
    for event in events:
        if _enum_value(event.event_type) != event_type:
            continue
        if tool is not None and event.tool_name != tool:
            continue
        if node is not None and event.node_name != node:
            continue
        count += 1
    return count


def _extract_answer(final_state: dict[str, Any]) -> str:
    """Pull human-visible answer text out of a final_state dict.

    Preference: last message content → dedicated answer keys.  Never raises.
    """
    if not isinstance(final_state, dict):
        return ""
    messages = final_state.get("messages")
    if isinstance(messages, list) and messages:
        last = messages[-1]
        content = last.get("content") if isinstance(last, dict) else getattr(last, "content", None)
        if isinstance(content, list):  # multimodal content blocks
            content = " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p) for p in content
            )
        if content:
            return str(content)
    for key in ("summary", "answer", "output", "response"):
        value = final_state.get(key)
        if value:
            return str(value)
    return ""


def _resolve_state_path(summary: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Resolve a dot path inside ``trajectory_summary['final_state']``."""
    final_state = summary.get("final_state")
    if not isinstance(final_state, dict):
        return False, None
    current: Any = final_state
    for segment in path.split("."):
        if not isinstance(current, dict) or segment not in current:
            return False, None
        current = current[segment]
    return True, current


def _evaluate_assertion(
    assertion: Any, run: Run, events: list[RunEvent]
) -> tuple[bool, str]:
    """Evaluate one assertion; returns ``(passed, reason)`` and never raises."""
    if not isinstance(assertion, dict):
        return False, f"断言必须是 JSON 对象，收到 {type(assertion).__name__}"
    try:
        return _evaluate_known_assertion(assertion, run, events)
    except AssertionValidationError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - a bad rule must not break scoring
        return False, f"断言求值异常：{exc}"


class AssertionValidationError(ValueError):
    """Raised when an assertion rule is malformed (treated as a failure)."""


def _require_str(assertion: dict[str, Any], key: str) -> str:
    value = assertion.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AssertionValidationError(f"字段 {key} 必须是非空字符串")
    return value


def _optional_int(assertion: dict[str, Any], key: str) -> int | None:
    if key not in assertion or assertion[key] is None:
        return None
    value = _as_int(assertion[key])
    if value is None:
        raise AssertionValidationError(f"字段 {key} 必须是非负整数")
    return value


def _evaluate_known_assertion(
    assertion: dict[str, Any], run: Run, events: list[RunEvent]
) -> tuple[bool, str]:
    a_type = assertion.get("type")
    if not isinstance(a_type, str) or not a_type:
        raise AssertionValidationError("缺少必填字段 type")
    if a_type not in _ALLOWED_ASSERTION_TYPES:
        raise AssertionValidationError(f"未知断言类型：{a_type}")

    summary = run.trajectory_summary or {}

    if a_type == "tool_called":
        tool = _require_str(assertion, "tool")
        min_calls = _optional_int(assertion, "min_calls")
        min_calls = 1 if min_calls is None else min_calls
        count = _count_events(events, "tool_call", tool=tool)
        return (
            count >= min_calls,
            f"工具 {tool} 调用 {count} 次，要求 >= {min_calls}",
        )

    if a_type == "node_visited":
        node = _require_str(assertion, "node")
        min_count = _optional_int(assertion, "min_count")
        min_count = 1 if min_count is None else min_count
        count = _count_events(events, "node_end", node=node)
        return (
            count >= min_count,
            f"节点 {node} 访问 {count} 次，要求 >= {min_count}",
        )

    if a_type == "event_count":
        event_type = _require_str(assertion, "event_type")
        minimum = _optional_int(assertion, "min")
        maximum = _optional_int(assertion, "max")
        count = _count_events(events, event_type)
        ok_min = minimum is None or count >= minimum
        ok_max = maximum is None or count <= maximum
        return (
            ok_min and ok_max,
            f"事件 {event_type} 命中 {count} 次，要求 min={minimum}, max={maximum}",
        )

    if a_type == "max_duration_ms":
        if "value" not in assertion:
            raise AssertionValidationError("缺少必填字段 value")
        limit = assertion["value"]
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit < 0:
            raise AssertionValidationError("字段 value 必须是非负数")
        duration = run.duration_ms
        if duration is None:
            return False, "运行耗时为未知（duration_ms 为空）"
        return duration <= limit, f"耗时 {duration}ms，要求 <= {limit}ms"

    if a_type == "no_exception":
        count = _count_events(events, "exception")
        return count == 0, f"异常事件 {count} 条，要求 0 条"

    if a_type == "fault_recovered":
        if "expected" not in assertion or not isinstance(assertion["expected"], bool):
            raise AssertionValidationError("字段 expected 必须是布尔值")
        expected = assertion["expected"]
        info = summary.get("fault_injection")
        if not isinstance(info, dict) or "recovered" not in info:
            return False, "缺少故障恢复信息（trajectory_summary.fault_injection.recovered）"
        actual = bool(info.get("recovered"))
        return actual == expected, f"recovered={actual}，要求 {expected}"

    if a_type in ("state_equals", "state_contains"):
        path = _require_str(assertion, "path")
        if "value" not in assertion:
            raise AssertionValidationError("缺少必填字段 value")
        expected_value = assertion["value"]
        found, actual_value = _resolve_state_path(summary, path)
        if not found:
            return False, f"final_state 中不存在路径 {path}"
        if a_type == "state_equals":
            return actual_value == expected_value, (
                f"{path} = {actual_value!r}，要求等于 {expected_value!r}"
            )
        if not isinstance(expected_value, str):
            raise AssertionValidationError("state_contains 的 value 必须是字符串")
        return expected_value in str(actual_value), (
            f"{path} = {actual_value!r}，要求包含 {expected_value!r}"
        )

    if a_type in ("answer_contains", "answer_not_contains"):
        value = _require_str(assertion, "value")
        answer = _extract_answer(summary.get("final_state") or {})
        if not answer:
            return False, "无法从 final_state 提取回答文本"
        if a_type == "answer_contains":
            return value.lower() in answer.lower(), (
                f"回答{'包含' if value.lower() in answer.lower() else '未包含'} {value!r}"
            )
        return value.lower() not in answer.lower(), (
            f"回答{'未包含' if value.lower() not in answer.lower() else '包含了'} {value!r}"
        )

    # Unreachable — guarded by _ALLOWED_ASSERTION_TYPES above.
    raise AssertionValidationError(f"未知断言类型：{a_type}")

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
        """Run user-provided deterministic assertions (placeholder).

        Each assertion is a JSON dict that will be evaluated by a small rule
        engine — Phase 1 keeps this simple; the rule engine itself is Phase 2.
        """
        assertions = case.expected.assertions
        if not assertions:
            return Score(
                run_id=run.id, case_id=case.id, metric="assertions",
                passed=True, reason="no assertions configured",
            )
        # Stub: treat as passed if any assertion exists (real evaluation TBD)
        return Score(
            run_id=run.id, case_id=case.id, metric="assertions",
            passed=True, reason=f"{len(assertions)} assertions, evaluation TBD",
            judge="deterministic",
        )

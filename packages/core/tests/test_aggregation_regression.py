"""Unit tests for trial aggregation, Flaky Rate and the regression gate.

No database required — these modules are pure functions over plain dicts.
"""

from __future__ import annotations

from agentlab.engine.regression import classify_case, compare_versions, evaluate_gate
from agentlab.enums import RegressionStatus, RunKind, ScoreStatus
from agentlab.models.domain import Baseline, Run
from agentlab.models.domain import TestCase as DomainTestCase
from agentlab.scoring.aggregate import aggregate_case_trials, flaky_rate
from agentlab.scoring.deterministic import DeterministicScorer
from agentlab.scoring.metrics import ExperimentMetrics, compute_experiment_metrics


def _run(run_id: str, case_id: str, kind: str, *, status: str = "completed",
         recovered: bool = False, propagated: bool = False) -> dict:
    return {
        "id": run_id,
        "case_id": case_id,
        "run_kind": kind,
        "status": status,
        "duration_ms": 10,
        "total_cost_usd": 0.0,
        "input_tokens": 1,
        "output_tokens": 1,
        "recovered": recovered,
        "fault_propagated": propagated,
        "fault_recognized": False,
    }


def _scores(passed: bool) -> list[dict]:
    return [{"metric": "m", "passed": passed}]


# ---------------------------------------------------------------------------
# Aggregation + Flaky Rate
# ---------------------------------------------------------------------------

def test_mixed_trials_are_flaky() -> None:
    runs = [
        _run("r1", "c1", "clean"),
        _run("r2", "c1", "clean"),
    ]
    scores = {"r1": _scores(True), "r2": _scores(False)}

    aggregates = aggregate_case_trials(runs, scores)
    assert len(aggregates) == 1
    assert aggregates[0]["status"] == ScoreStatus.FLAKY.value
    assert aggregates[0]["trials_total"] == 2
    assert aggregates[0]["trials_passed"] == 1
    assert flaky_rate(aggregates) == 1.0


def test_all_pass_is_stable() -> None:
    runs = [_run("r1", "c1", "clean"), _run("r2", "c1", "clean")]
    scores = {"r1": _scores(True), "r2": _scores(True)}
    aggregates = aggregate_case_trials(runs, scores)
    assert aggregates[0]["status"] == ScoreStatus.PASSED.value
    assert flaky_rate(aggregates) == 0.0


def test_flaky_is_grouped_per_run_kind() -> None:
    """CLEAN passes and FAULTED fails — that is not flakiness."""
    runs = [
        _run("r1", "c1", "clean"),
        _run("r2", "c1", "faulted"),
    ]
    scores = {"r1": _scores(True), "r2": _scores(False)}
    aggregates = aggregate_case_trials(runs, scores)
    assert {a["status"] for a in aggregates} == {
        ScoreStatus.PASSED.value, ScoreStatus.FAILED.value,
    }
    assert flaky_rate(aggregates) == 0.0


def test_recovery_and_propagation_rates() -> None:
    runs = [
        _run("c1", "case", "clean"),
        _run("f1", "case", "faulted", status="failed", propagated=True),
        _run("m1", "case", "mitigated", recovered=True),
    ]
    scores = {
        "c1": _scores(True),
        "m1": _scores(True),
    }
    aggregates = aggregate_case_trials(runs, scores)
    metrics = compute_experiment_metrics(runs=runs, case_scores=aggregates)

    # Two fault runs: one propagated, one recovered.
    assert metrics.fault_recovery_rate == 0.5
    assert metrics.fault_propagation_rate == 0.5


# ---------------------------------------------------------------------------
# Regression gate
# ---------------------------------------------------------------------------

def test_classify_case() -> None:
    assert classify_case("passed", "failed") == RegressionStatus.REGRESSED
    assert classify_case("failed", "passed") == RegressionStatus.IMPROVED
    assert classify_case("passed", "passed") == RegressionStatus.UNCHANGED


def test_gate_reports_regression_and_improvement() -> None:
    baseline = ExperimentMetrics(
        pass_rate=0.9, fault_recovery_rate=0.8, fault_propagation_rate=0.1,
        flaky_rate=0.0, p95_duration_ms=100, avg_cost_usd=0.01,
        replay_consistency_rate=1.0,
    )
    worse = ExperimentMetrics(
        pass_rate=0.7, fault_recovery_rate=0.8, fault_propagation_rate=0.1,
        flaky_rate=0.0, p95_duration_ms=100, avg_cost_usd=0.01,
        replay_consistency_rate=1.0,
    )
    better = ExperimentMetrics(
        pass_rate=0.95, fault_recovery_rate=0.9, fault_propagation_rate=0.1,
        flaky_rate=0.0, p95_duration_ms=100, avg_cost_usd=0.01,
        replay_consistency_rate=1.0,
    )

    assert evaluate_gate(baseline, worse).overall_status == RegressionStatus.REGRESSED
    assert evaluate_gate(baseline, better).overall_status == RegressionStatus.IMPROVED


def test_compare_versions_builds_report() -> None:
    baseline = Baseline(
        id="b1",
        agent_id="a1",
        agent_version_id="v1",
        suite_id="s1",
        pass_rate=1.0,
        fault_recovery_rate=1.0,
        summary={
            "metrics": {"pass_rate": 1.0, "replay_consistency_rate": 1.0},
            "per_case": [{"case_id": "c1", "status": "passed"}],
        },
    )
    candidate = ExperimentMetrics(pass_rate=0.0, replay_consistency_rate=1.0)

    report = compare_versions(
        baseline=baseline,
        candidate=candidate,
        baseline_cases=[{"case_id": "c1", "status": "passed"}],
        candidate_cases=[{"case_id": "c1", "status": "failed"}],
    )
    assert report.overall_status == RegressionStatus.REGRESSED
    assert report.gate_passed is False
    assert report.per_case[0]["regression_status"] == "regressed"


# ---------------------------------------------------------------------------
# Fault behaviour scoring
# ---------------------------------------------------------------------------

def _domain_run(kind: RunKind, fault_info: dict | None) -> Run:
    return Run(
        experiment_id="e1",
        case_id="c1",
        run_kind=kind,
        agent_id="a1",
        agent_version_id="v1",
        trajectory_summary={"fault_injection": fault_info} if fault_info else {},
    )


def _case() -> DomainTestCase:
    return DomainTestCase(suite_id="s1", title="t", input={"query": "x"})


def _events() -> list:
    return []


def test_mitigated_recovery_metric() -> None:
    scorer = DeterministicScorer()
    run = _domain_run(
        RunKind.MITIGATED,
        {"faults_injected": 1, "recovered": True, "propagated": False,
         "recovery_actions": ["retry_after_error"]},
    )
    result = scorer.score(run, _case(), _events())
    recovery = next(s for s in result.scores if s.metric == "fault_recovery")
    assert recovery.passed is True
    assert result.overall_status == ScoreStatus.PASSED


def test_faulted_propagation_metric() -> None:
    scorer = DeterministicScorer()
    run = _domain_run(
        RunKind.FAULTED,
        {"faults_injected": 1, "recovered": False, "propagated": True},
    )
    result = scorer.score(run, _case(), _events())
    propagation = next(s for s in result.scores if s.metric == "fault_propagation")
    assert propagation.passed is False


def test_clean_run_has_no_fault_metric() -> None:
    scorer = DeterministicScorer()
    result = scorer.score(_domain_run(RunKind.CLEAN, None), _case(), _events())
    assert all(s.metric != "fault_recovery" for s in result.scores)

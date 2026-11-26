"""Aggregate experiment metrics.

References:
    * The AgentLab build plan, section "七、核心指标" — the nine headline
      metrics (pass rate, fault recovery rate, fault propagation rate, …).
    * confident-ai/deepeval ``metrics/agent/task_completion.py`` and
      ``step_efficiency.py`` — definitions for task-completion and
      step-efficiency scores.  AgentLab adopts the same metric names but
      computes them from recorded trajectories rather than an external SDK.

These metrics are pure functions of Run / Score records — they are what the
report page and the regression gate (``engine/regression.py``) consume.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import mean
from typing import Any, Iterable

from agentlab.enums import RegressionStatus, RunKind, ScoreStatus


@dataclass
class ExperimentMetrics:
    """All headline metrics for one experiment (or one baseline snapshot)."""

    total_cases: int = 0
    total_runs: int = 0

    # Pass / fail
    pass_rate: float = 0.0              # passed cases / total cases
    cases_passed: int = 0
    cases_failed: int = 0

    # Fault behaviour (computed over FAULTED runs)
    fault_recovery_rate: float = 0.0    # faulted runs that still passed / total faulted
    fault_propagation_rate: float = 0.0  # faulted runs with downstream errors / total faulted
    anomaly_recognition_rate: float = 0.0  # faulted runs that identified the fault

    # Reliability
    flaky_rate: float = 0.0             # cases with mixed trial outcomes / total
    replay_consistency_rate: float = 0.0  # replay pre-fault trajectory matches clean

    # Cost / latency
    p95_duration_ms: int = 0
    avg_duration_ms: int = 0
    avg_cost_usd: float = 0.0
    total_input_tokens: int = 0
    total_output_tokens: int = 0

    # DeepEval-aligned
    task_completion: float = 0.0        # fraction of cases reaching final status
    step_efficiency: float = 0.0        # 1 - (wasteful steps / total steps), higher better

    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------

def percentile(values: list[int | float], pct: float) -> float:
    """Nearest-rank percentile (0–100)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return float(ordered[f])
    return float(ordered[f] + (ordered[c] - ordered[f]) * (k - f))


def compute_experiment_metrics(
    *,
    runs: Iterable[dict[str, Any]],
    case_scores: Iterable[dict[str, Any]],
) -> ExperimentMetrics:
    """Aggregate metrics from raw run rows and per-case score rows.

    Inputs are plain dicts (as returned by the API / ORM) so this function
    stays free of SQLAlchemy and can be unit-tested with fixtures.
    """
    run_list = list(runs)
    score_list = list(case_scores)

    m = ExperimentMetrics(total_runs=len(run_list), total_cases=len(score_list))

    if not score_list:
        return m

    # Pass / fail
    passed = [s for s in score_list if s.get("status") == ScoreStatus.PASSED.value]
    failed = [s for s in score_list if s.get("status") == ScoreStatus.FAILED.value]
    m.cases_passed = len(passed)
    m.cases_failed = len(failed)
    m.pass_rate = m.cases_passed / m.total_cases if m.total_cases else 0.0
    m.task_completion = m.pass_rate

    # Flaky
    flaky = [s for s in score_list if s.get("status") == ScoreStatus.FLAKY.value]
    m.flaky_rate = len(flaky) / m.total_cases if m.total_cases else 0.0

    # Fault behaviour — every run that had faults injected (FAULTED + MITIGATED).
    # "故障运行数" in the plan covers both groups: FAULTED measures propagation,
    # MITIGATED measures whether an explicit recovery strategy worked.
    fault_kinds = {RunKind.FAULTED.value, RunKind.MITIGATED.value}
    faulted = [r for r in run_list if r.get("run_kind") in fault_kinds]
    if faulted:
        recovered = [r for r in faulted if r.get("recovered")]
        propagated = [r for r in faulted if r.get("fault_propagated")]
        recognized = [r for r in faulted if r.get("fault_recognized")]
        m.fault_recovery_rate = len(recovered) / len(faulted)
        m.fault_propagation_rate = len(propagated) / len(faulted)
        m.anomaly_recognition_rate = len(recognized) / len(faulted)

    # Replay consistency
    consistent = [s for s in score_list if s.get("replay_consistent")]
    m.replay_consistency_rate = len(consistent) / m.total_cases if m.total_cases else 0.0

    # Duration
    durations = [r["duration_ms"] for r in run_list if r.get("duration_ms")]
    if durations:
        m.p95_duration_ms = int(percentile(durations, 95))
        m.avg_duration_ms = int(mean(durations))

    # Cost / tokens
    costs = [r["total_cost_usd"] for r in run_list if r.get("total_cost_usd") is not None]
    m.avg_cost_usd = float(mean(costs)) if costs else 0.0
    m.total_input_tokens = sum(int(r.get("input_tokens") or 0) for r in run_list)
    m.total_output_tokens = sum(int(r.get("output_tokens") or 0) for r in run_list)

    # Step efficiency: 1 - ratio of cases exceeding expected max steps
    over_steps = [s for s in score_list if s.get("exceeded_max_steps")]
    m.step_efficiency = 1.0 - (len(over_steps) / m.total_cases if m.total_cases else 0.0)

    return m


def diff_metrics(
    baseline: ExperimentMetrics,
    candidate: ExperimentMetrics,
) -> dict[str, dict[str, float]]:
    """Return per-metric absolute and relative differences (candidate − baseline)."""
    out: dict[str, dict[str, float]] = {}
    for field_name in (
        "pass_rate",
        "fault_recovery_rate",
        "fault_propagation_rate",
        "flaky_rate",
        "replay_consistency_rate",
        "p95_duration_ms",
        "avg_duration_ms",
        "avg_cost_usd",
        "task_completion",
        "step_efficiency",
    ):
        b = getattr(baseline, field_name)
        c = getattr(candidate, field_name)
        out[field_name] = {
            "baseline": float(b),
            "candidate": float(c),
            "absolute_diff": float(c) - float(b),
            "relative_diff": (float(c) - float(b)) / float(b) if b else 0.0,
        }
    return out

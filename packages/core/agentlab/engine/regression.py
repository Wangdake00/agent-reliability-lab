"""Version regression engine (self-built).

Reference list self-built item 3:
    AgentCheck only produces single-experiment results — it has no notion of
    comparing two agent versions.  AgentLab aggregates metrics from a
    baseline version and a candidate version, computes quantitative
    differences, classifies each case, and applies the quality gate.

Inputs are plain dicts (API/ORM-shaped) so this module is testable without a
database.  See :class:`agentlab.scoring.metrics.ExperimentMetrics`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from agentlab.config.quality_gate import QualityGateConfig, load_quality_gate
from agentlab.enums import RegressionStatus
from agentlab.models.domain import Baseline, RegressionReport
from agentlab.scoring.metrics import ExperimentMetrics, diff_metrics


# ---------------------------------------------------------------------------
# Per-case classification
# ---------------------------------------------------------------------------

def classify_case(
    baseline_status: str | None,
    candidate_status: str | None,
) -> RegressionStatus:
    """Map (baseline, candidate) case outcomes to a regression label."""
    b = baseline_status
    c = candidate_status
    if b == "passed" and c == "passed":
        return RegressionStatus.UNCHANGED
    if b == "passed" and c != "passed":
        return RegressionStatus.REGRESSED
    if b != "passed" and c == "passed":
        return RegressionStatus.IMPROVED
    if b != "passed" and c != "passed":
        return RegressionStatus.UNCHANGED
    if b is None and c != "passed":
        return RegressionStatus.NEW_FAILURE
    return RegressionStatus.UNCHANGED


# ---------------------------------------------------------------------------
# Gate evaluation
# ---------------------------------------------------------------------------

@dataclass
class GateResult:
    passed: bool
    failures: list[str]
    overall_status: RegressionStatus


def evaluate_gate(
    baseline: ExperimentMetrics,
    candidate: ExperimentMetrics,
    config: QualityGateConfig | None = None,
    *,
    new_failure_count: int = 0,
) -> GateResult:
    """Apply threshold rules; return pass/fail + human-readable failure list."""
    cfg = config or load_quality_gate()
    failures: list[str] = []

    def _drop(name: str, b: float, c: float, limit: float | None, higher_is_better: bool) -> None:
        if limit is None:
            return
        delta = c - b
        # A "drop" is bad when higher_is_better; a "rise" is bad otherwise.
        bad_delta = -delta if higher_is_better else delta
        if bad_delta > limit + 1e-9:
            failures.append(
                f"{name}: baseline={b:.4f} candidate={c:.4f} "
                f"({'drop' if higher_is_better else 'rise'}={bad_delta:.4f} > limit {limit}"
            )

    def _pct_rise(name: str, b: float, c: float, limit: float | None) -> None:
        if limit is None or b <= 0:
            return
        pct = (c - b) / b * 100.0
        if pct > limit + 1e-9:
            failures.append(f"{name}: +{pct:.1f}% > limit {limit}%")

    _drop("pass_rate", baseline.pass_rate, candidate.pass_rate, cfg.pass_rate_drop_max, True)
    _drop("recovery_rate", baseline.fault_recovery_rate, candidate.fault_recovery_rate,
          cfg.recovery_rate_drop_max, True)
    _drop("propagation_rate", baseline.fault_propagation_rate, candidate.fault_propagation_rate,
          cfg.propagation_rate_rise_max, False)
    _drop("flaky_rate", baseline.flaky_rate, candidate.flaky_rate,
          cfg.flaky_rate_rise_max, False)
    _pct_rise("p95_duration", baseline.p95_duration_ms, candidate.p95_duration_ms,
              cfg.p95_duration_increase_pct_max)
    _pct_rise("cost", baseline.avg_cost_usd, candidate.avg_cost_usd,
              cfg.cost_increase_pct_max)

    if cfg.replay_consistency_min is not None:
        if candidate.replay_consistency_rate < cfg.replay_consistency_min - 1e-9:
            failures.append(
                f"replay_consistency: {candidate.replay_consistency_rate:.4f} "
                f"< min {cfg.replay_consistency_min}"
            )

    if new_failure_count > 0 and not cfg.allow_new_failure:
        failures.append(f"new_failures: {new_failure_count} (allow_new_failure=false)")

    # Overall status — any gate failure counts as a regression (a metric drop,
    # a flaky-rate rise, or a brand-new failing case).
    has_regression = bool(failures)
    improved = (
        candidate.pass_rate > baseline.pass_rate
        or candidate.fault_recovery_rate > baseline.fault_recovery_rate
    ) and not has_regression

    if has_regression:
        overall = RegressionStatus.REGRESSED
    elif improved:
        overall = RegressionStatus.IMPROVED
    else:
        overall = RegressionStatus.UNCHANGED

    return GateResult(passed=not failures, failures=failures, overall_status=overall)


# ---------------------------------------------------------------------------
# End-to-end comparison
# ---------------------------------------------------------------------------

def compare_versions(
    *,
    baseline: Baseline,
    candidate: ExperimentMetrics,
    baseline_cases: Iterable[dict[str, Any]],
    candidate_cases: Iterable[dict[str, Any]],
    gate_config: QualityGateConfig | None = None,
) -> RegressionReport:
    """Build a full :class:`RegressionReport` from baseline + candidate data."""
    # Baseline.summary carries the full metrics snapshot under "metrics";
    # older / hand-built baselines may store metrics fields at the top level.
    summary = dict(baseline.summary or {})
    metrics_payload = summary.get("metrics") or summary
    allowed = set(ExperimentMetrics.__dataclass_fields__)
    extra_metrics = {
        k: v for k, v in metrics_payload.items()
        if k in allowed and not isinstance(v, (dict, list))
    }
    metric_kwargs: dict[str, Any] = {
        "pass_rate": baseline.pass_rate,
        "fault_recovery_rate": baseline.fault_recovery_rate,
        "fault_propagation_rate": baseline.fault_propagation_rate,
        "flaky_rate": baseline.flaky_rate,
        "p95_duration_ms": baseline.p95_duration_ms,
        "avg_cost_usd": baseline.avg_cost_usd,
    }
    # Summary values (e.g. replay_consistency_rate) fill the remaining fields;
    # explicit columns always win over the summary snapshot.
    metric_kwargs.update({
        k: v for k, v in extra_metrics.items() if k not in metric_kwargs
    })
    baseline_metrics = ExperimentMetrics(**metric_kwargs)

    # Per-case classification
    base_map = {c["case_id"]: c.get("status") for c in baseline_cases}
    cand_map = {c["case_id"]: c.get("status") for c in candidate_cases}
    all_cases = sorted(set(base_map) | set(cand_map))

    per_case: list[dict[str, Any]] = []
    new_failures = 0
    for case_id in all_cases:
        label = classify_case(base_map.get(case_id), cand_map.get(case_id))
        if label == RegressionStatus.NEW_FAILURE:
            new_failures += 1
        per_case.append({
            "case_id": case_id,
            "baseline_status": base_map.get(case_id),
            "candidate_status": cand_map.get(case_id),
            "regression_status": label.value,
        })

    gate = evaluate_gate(
        baseline_metrics, candidate, gate_config, new_failure_count=new_failures
    )
    diff = diff_metrics(baseline_metrics, candidate)

    return RegressionReport(
        baseline_id=baseline.id,
        candidate_experiment_id="",  # caller fills from experiment
        overall_status=gate.overall_status,
        gate_passed=gate.passed,
        gate_failures=gate.failures,
        metrics_diff=diff,
        per_case=per_case,
    )

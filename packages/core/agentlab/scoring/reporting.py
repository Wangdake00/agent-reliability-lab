"""Experiment reporting: aggregation, baselines and version regression.

Bridges the repository layer to the pure scoring / metrics / regression
modules so that the API, the worker and the CLI all produce identical
numbers.  Everything here is read-mostly; the only writes are baseline
snapshots and regression reports.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agentlab.config.quality_gate import QualityGateConfig
from agentlab.engine.regression import compare_versions
from agentlab.enums import RunKind
from agentlab.models.domain import Baseline
from agentlab.scoring.aggregate import aggregate_case_trials, flaky_case_ids
from agentlab.scoring.metrics import ExperimentMetrics, compute_experiment_metrics

if TYPE_CHECKING:
    from agentlab.db.repositories import Repositories


def _enum_value(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


# ---------------------------------------------------------------------------
# Report container
# ---------------------------------------------------------------------------

@dataclass
class ExperimentReport:
    """Everything the report page / regression gate needs for one experiment."""

    experiment_id: str
    metrics: ExperimentMetrics
    run_rows: list[dict[str, Any]] = field(default_factory=list)
    scores_by_run: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    per_case: list[dict[str, Any]] = field(default_factory=list)

    @property
    def flaky_cases(self) -> list[str]:
        return flaky_case_ids(self.per_case)

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "metrics": self.metrics.to_dict(),
            "flaky_cases": self.flaky_cases,
            "per_case": self.per_case,
            "runs": self.run_rows,
        }


# ---------------------------------------------------------------------------
# Loading + aggregation
# ---------------------------------------------------------------------------

def _run_row(run: Any) -> dict[str, Any]:
    """Flatten one ORM run into the dict shape the metrics functions consume."""
    summary = run.trajectory_summary or {}
    metadata = run.metadata or {}
    fault_info = summary.get("fault_injection") or metadata.get("fault_injection") or {}
    return {
        "id": run.id,
        "case_id": run.case_id,
        "run_kind": _enum_value(run.run_kind),
        "status": _enum_value(run.status),
        "duration_ms": run.duration_ms,
        "total_cost_usd": run.total_cost_usd,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "recovered": bool(fault_info.get("recovered")),
        "fault_propagated": bool(fault_info.get("propagated")),
        "fault_recognized": bool(fault_info.get("recognized")),
        "fault_injection": fault_info,
        # internal — consumed by _mark_replay_consistency, then removed
        "_trace": list(summary.get("final_state_trace") or []),
    }


def _trace_key(entry: dict[str, Any]) -> tuple[Any, ...]:
    """Normalize a trace entry for pre-fault byte-level comparison."""
    return (
        entry.get("node"),
        entry.get("tool"),
        entry.get("retrieval"),
        entry.get("call_index"),
        json.dumps(entry.get("args", {}), sort_keys=True, default=str),
    )


def _prefix_matches(clean_trace: list[dict], fault_trace: list[dict]) -> bool:
    """True if the fault run's pre-divergence trace equals the CLEAN trace."""
    fault_at = next(
        (i for i, e in enumerate(fault_trace)
         if isinstance(e, dict) and e.get("fault")),
        None,
    )
    if fault_at is None:
        return True
    prefix = fault_trace[:fault_at]
    if len(clean_trace) < len(prefix):
        return False
    return (
        [_trace_key(e) for e in clean_trace[:len(prefix)]]
        == [_trace_key(e) for e in prefix]
    )


def _mark_replay_consistency(run_rows: list[dict[str, Any]]) -> None:
    """Attach ``replay_consistent`` to every run row.

    CLEAN runs are trivially consistent.  Fault runs are consistent when the
    recorded pre-fault trace matches the CLEAN trace for the same case
    (controlled replay guarantee).
    """
    clean_by_case: dict[str, list[dict]] = {}
    for row in run_rows:
        if row["run_kind"] == RunKind.CLEAN.value:
            clean_by_case.setdefault(row["case_id"], row["_trace"])

    for row in run_rows:
        if row["run_kind"] == RunKind.CLEAN.value:
            row["replay_consistent"] = True
        elif row.get("status") != "completed" or not row["_trace"]:
            # 运行失败 / 无轨迹 → 无法验证故障点前一致性
            row["replay_consistent"] = False
        else:
            clean_trace = clean_by_case.get(row["case_id"], [])
            row["replay_consistent"] = _prefix_matches(clean_trace, row["_trace"])


async def build_experiment_report(
    repos: Repositories, experiment_id: str
) -> ExperimentReport:
    """Load runs + scores, aggregate trials, compute headline metrics."""
    runs = await repos.runs.list_by_experiment(experiment_id)

    run_rows: list[dict[str, Any]] = []
    scores_by_run: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        score_orms = await repos.scores.list(run_id=run.id, limit=1000)
        scores_by_run[run.id] = [
            {
                "metric": s.metric,
                "passed": bool(s.passed),
                "score": s.score,
                "reason": s.reason,
                "judge": s.judge,
            }
            for s in score_orms
        ]
        run_rows.append(_run_row(run))

    _mark_replay_consistency(run_rows)
    per_case = aggregate_case_trials(run_rows, scores_by_run)
    metrics = compute_experiment_metrics(runs=run_rows, case_scores=per_case)
    for row in run_rows:
        row.pop("_trace", None)

    return ExperimentReport(
        experiment_id=experiment_id,
        metrics=metrics,
        run_rows=run_rows,
        scores_by_run=scores_by_run,
        per_case=per_case,
    )


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------

async def capture_baseline(repos: Repositories, experiment_id: str) -> Any:
    """Snapshot an experiment's metrics as a reusable baseline."""
    exp = await repos.experiments.get(experiment_id)
    if exp is None:
        raise ValueError(f"experiment {experiment_id} not found")

    report = await build_experiment_report(repos, experiment_id)
    m = report.metrics

    return await repos.baselines.create(
        agent_id=exp.agent_id,
        agent_version_id=exp.agent_version_id,
        suite_id=exp.suite_id,
        fault_plan_id=exp.fault_plan_id,
        pass_rate=m.pass_rate,
        fault_recovery_rate=m.fault_recovery_rate,
        fault_propagation_rate=m.fault_propagation_rate,
        flaky_rate=m.flaky_rate,
        p95_duration_ms=m.p95_duration_ms,
        avg_cost_usd=m.avg_cost_usd,
        summary={
            "metrics": m.to_dict(),
            "per_case": report.per_case,
            "experiment_id": experiment_id,
        },
    )


# ---------------------------------------------------------------------------
# Regression comparison
# ---------------------------------------------------------------------------

async def build_regression_report(
    repos: Repositories,
    *,
    baseline_id: str,
    candidate_experiment_id: str,
    gate_config: QualityGateConfig | None = None,
) -> Any:
    """Compare a candidate experiment against a stored baseline; persist the result."""
    baseline_orm = await repos.baselines.get(baseline_id)
    if baseline_orm is None:
        raise ValueError(f"baseline {baseline_id} not found")

    exp = await repos.experiments.get(candidate_experiment_id)
    if exp is None:
        raise ValueError(f"experiment {candidate_experiment_id} not found")

    report = await build_experiment_report(repos, candidate_experiment_id)

    baseline = Baseline(
        id=baseline_orm.id,
        agent_id=baseline_orm.agent_id,
        agent_version_id=baseline_orm.agent_version_id,
        suite_id=baseline_orm.suite_id,
        fault_plan_id=baseline_orm.fault_plan_id,
        pass_rate=baseline_orm.pass_rate,
        fault_recovery_rate=baseline_orm.fault_recovery_rate,
        fault_propagation_rate=baseline_orm.fault_propagation_rate,
        flaky_rate=baseline_orm.flaky_rate,
        p95_duration_ms=baseline_orm.p95_duration_ms,
        avg_cost_usd=baseline_orm.avg_cost_usd,
        summary=baseline_orm.summary or {},
    )

    if gate_config is None and exp.quality_gate:
        gate_config = QualityGateConfig.from_dict(exp.quality_gate)

    baseline_cases = (baseline_orm.summary or {}).get("per_case", [])
    result = compare_versions(
        baseline=baseline,
        candidate=report.metrics,
        baseline_cases=baseline_cases,
        candidate_cases=report.per_case,
        gate_config=gate_config,
    )

    return await repos.reports.create(
        baseline_id=baseline_id,
        candidate_experiment_id=candidate_experiment_id,
        overall_status=result.overall_status,
        gate_passed=result.gate_passed,
        gate_failures=result.gate_failures,
        metrics_diff=result.metrics_diff,
        per_case=result.per_case,
    )


__all__ = [
    "ExperimentReport",
    "build_experiment_report",
    "build_regression_report",
    "capture_baseline",
]

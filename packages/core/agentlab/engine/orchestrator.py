"""Experiment orchestrator.

Responsibilities:
    * Expand an :class:`Experiment` definition into concrete :class:`Run` records
      covering every combination of (case × run_kind × trial).
    * Maintain the experiment state machine (DRAFT → QUEUED → RUNNING → ...).
    * Hand each run to the worker and collect results.

Orchestration is intentionally **decoupled** from the worker execution path —
the orchestrator only produces Run rows and enqueues tasks.  Actual execution
happens inside :mod:`agentlab.executor` run on a Celery worker.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from agentlab.config import Settings, get_settings
from agentlab.enums import ExperimentStatus, RunKind
from agentlab.models.domain import (
    AgentVersion,
    Experiment,
    FaultPlan,
    Run,
    RunStatus,
    TestCase,
    TestSuite,
)


class ExperimentOrchestrator:
    """Turns a high-level experiment definition into run-level work items."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    # ------------------------------------------------------------------
    # Expansion
    # ------------------------------------------------------------------

    def expand(self, experiment: Experiment, suite: TestSuite, cases: list[TestCase]) -> list[Run]:
        """Produce the flat list of Run objects the experiment must execute."""
        runs: list[Run] = []

        run_kinds: list[RunKind] = [RunKind.CLEAN, RunKind.FAULTED]
        if experiment.enable_mitigation:
            run_kinds.append(RunKind.MITIGATED)

        # Clean-only experiment: skip faulted/mitigated
        if experiment.fault_plan_id is None:
            run_kinds = [RunKind.CLEAN]

        for case in cases:
            for run_kind in run_kinds:
                for trial_no in range(experiment.repeat_count):
                    dedup_key = Run.build_dedup_key(
                        experiment.id, case.id, run_kind, trial_no
                    )
                    runs.append(
                        Run(
                            experiment_id=experiment.id,
                            case_id=case.id,
                            run_kind=run_kind,
                            trial_no=trial_no,
                            agent_id=experiment.agent_id,
                            agent_version_id=experiment.agent_version_id,
                            dedup_key=dedup_key,
                            timeout_seconds=experiment.timeout_seconds,
                        )
                    )

        return runs

    # ------------------------------------------------------------------
    # State transitions
    # ------------------------------------------------------------------

    def next_status(self, current: ExperimentStatus, event: str) -> ExperimentStatus | None:
        """Apply an event to the experiment state machine.

        Valid transitions:
            draft      --submit-->    queued
            queued     --start-->     running
            running    --complete-->  completed
            running    --fail-->      failed
            running    --cancel-->    cancelled
            running    --eval-start--> evaluating
            evaluating --complete-->  completed
            evaluating --fail-->      failed
        """
        table: dict[tuple[ExperimentStatus, str], ExperimentStatus] = {
            (ExperimentStatus.DRAFT, "submit"): ExperimentStatus.QUEUED,
            (ExperimentStatus.QUEUED, "start"): ExperimentStatus.RUNNING,
            (ExperimentStatus.RUNNING, "complete"): ExperimentStatus.COMPLETED,
            (ExperimentStatus.RUNNING, "fail"): ExperimentStatus.FAILED,
            (ExperimentStatus.RUNNING, "cancel"): ExperimentStatus.CANCELLED,
            (ExperimentStatus.RUNNING, "eval-start"): ExperimentStatus.EVALUATING,
            (ExperimentStatus.EVALUATING, "complete"): ExperimentStatus.COMPLETED,
            (ExperimentStatus.EVALUATING, "fail"): ExperimentStatus.FAILED,
        }
        return table.get((current, event))

    # ------------------------------------------------------------------
    # Summary helpers
    # ------------------------------------------------------------------

    @staticmethod
    def aggregate_run_statuses(runs: list[Run]) -> dict[str, int]:
        """Count runs by status."""
        counts: dict[str, int] = {s.value: 0 for s in RunStatus}
        for run in runs:
            counts[run.status.value] = counts.get(run.status.value, 0) + 1
        return counts

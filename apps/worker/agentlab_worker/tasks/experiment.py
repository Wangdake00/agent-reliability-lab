"""Celery tasks — experiment lifecycle entry-points."""

from __future__ import annotations

from typing import Any

from celery import shared_task
import structlog

log = structlog.get_logger(__name__)


@shared_task(name="agentlab.run_experiment", bind=True)
async def run_experiment(self, experiment_id: str) -> dict[str, Any]:
    """Expand the experiment into runs and execute each one.

    Phase 0 skeleton — just logs the task and returns.  Real execution
    calls the orchestrator, then dispatches per-run tasks to the executor.
    """
    log.info("run_experiment.started", experiment_id=experiment_id, task_id=self.request.id)

    # Real implementation:
    #   1. Load Experiment, TestSuite, FaultPlan from DB.
    #   2. Expand via ExperimentOrchestrator.expand(...).
    #   3. Persist Run records.
    #   4. Dispatch run_run.delay(run_id=...) for each.
    #   5. Wait / fan-out / collect results.
    #   6. Mark experiment completed and trigger scoring.

    return {
        "experiment_id": experiment_id,
        "status": "queued",
        "task_id": self.request.id,
    }


@shared_task(name="agentlab.run_run", bind=True)
async def run_run(self, run_id: str) -> dict[str, Any]:
    """Execute a single Run (one case × kind × trial).

    Real implementation:
        1. Load Run + TestCase + AgentVersion + FaultPlan.
        2. Build adapter (LangGraphAdapter).
        3. Wrap calls with FaultInjectionEngine.
        4. Record responses during CLEAN run.
        5. Execute FAULTED / MITIGATED with fork/replay.
        6. Persist RunEvent + final Run status.
        7. Return summary.
    """
    log.info("run_run.started", run_id=run_id, task_id=self.request.id)
    return {"run_id": run_id, "status": "pending"}


@shared_task(name="agentlab.score_run", bind=True)
async def score_run(self, run_id: str) -> dict[str, Any]:
    """Run deterministic scoring on a completed Run."""
    log.info("score_run.started", run_id=run_id, task_id=self.request.id)
    return {"run_id": run_id, "scores": []}


@shared_task(name="agentlab.finalize_experiment", bind=True)
async def finalize_experiment(self, experiment_id: str) -> dict[str, Any]:
    """Aggregate all run scores, compute metrics, and write a report."""
    log.info("finalize_experiment.started", experiment_id=experiment_id, task_id=self.request.id)
    return {"experiment_id": experiment_id, "summary": {}}

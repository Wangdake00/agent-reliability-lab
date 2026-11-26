"""Unit tests for the SSE / polling progress snapshot (pure function)."""

from __future__ import annotations

from agentlab.enums import ExperimentStatus, RunKind, RunStatus
from agentlab.scoring.progress import build_progress_snapshot


def test_running_experiment_progress() -> None:
    experiment = {"id": "e1", "name": "demo", "status": "running"}
    runs = [
        {"id": "r1", "case_id": "c1", "run_kind": "clean", "trial_no": 0,
         "status": "completed", "duration_ms": 10},
        {"id": "r2", "case_id": "c1", "run_kind": "faulted", "trial_no": 0,
         "status": "failed", "duration_ms": 20},
        {"id": "r3", "case_id": "c1", "run_kind": "mitigated", "trial_no": 0,
         "status": "running", "duration_ms": None},
    ]
    snap = build_progress_snapshot(experiment, runs)

    assert snap["experiment_id"] == "e1"
    assert snap["status"] == "running"
    assert snap["terminal"] is False
    assert snap["total_runs"] == 3
    assert snap["finished_runs"] == 2
    assert snap["percent"] == 66.7
    assert snap["status_counts"]["completed"] == 1
    assert snap["status_counts"]["failed"] == 1
    assert snap["status_counts"]["running"] == 1
    assert snap["status_counts"]["pending"] == 0
    assert snap["runs"][0]["id"] == "r1"


def test_terminal_experiment_with_no_runs_is_complete() -> None:
    snap = build_progress_snapshot(
        {"id": "e2", "name": "empty", "status": "completed"}, []
    )
    assert snap["terminal"] is True
    assert snap["percent"] == 100.0
    assert snap["total_runs"] == 0


def test_cancelled_runs_count_as_finished() -> None:
    snap = build_progress_snapshot(
        {"id": "e3", "name": "budget", "status": "cancelled"},
        [
            {"id": "r1", "case_id": "c1", "run_kind": "clean", "trial_no": 0,
             "status": "completed"},
            {"id": "r2", "case_id": "c2", "run_kind": "clean", "trial_no": 0,
             "status": "cancelled"},
        ],
    )
    assert snap["terminal"] is True
    assert snap["finished_runs"] == 2
    assert snap["percent"] == 100.0


def test_supports_enum_objects() -> None:
    class Obj:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    experiment = Obj(id="e4", name="enums", status=ExperimentStatus.RUNNING)
    run = Obj(
        id="r1", case_id="c1", run_kind=RunKind.CLEAN, trial_no=0,
        status=RunStatus.COMPLETED, duration_ms=5,
        started_at=None, finished_at=None, error_message=None,
    )
    snap = build_progress_snapshot(experiment, [run])
    assert snap["status"] == "running"
    assert snap["runs"][0]["run_kind"] == "clean"
    assert snap["runs"][0]["status"] == "completed"

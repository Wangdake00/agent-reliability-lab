"""Experiment progress snapshots for SSE / polling.

纯函数，不依赖数据库会话：API 读取 ORM 行后传入即可，单元测试也能直接
用轻量对象或 dict 验证。SSE 端点复用同一份结构，保证轮询与推流一致。
"""

from __future__ import annotations

from typing import Any

from agentlab.enums import ExperimentStatus, RunStatus

TERMINAL_EXPERIMENT_STATUSES = {
    ExperimentStatus.COMPLETED.value,
    ExperimentStatus.FAILED.value,
    ExperimentStatus.CANCELLED.value,
}

TERMINAL_RUN_STATUSES = {
    RunStatus.COMPLETED.value,
    RunStatus.FAILED.value,
    RunStatus.CANCELLED.value,
    RunStatus.TIMEOUT.value,
}


def _value(obj: Any) -> Any:
    """Return the enum value when present, otherwise the raw value."""
    return getattr(obj, "value", obj)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def build_progress_snapshot(experiment: Any, runs: list[Any]) -> dict[str, Any]:
    """Build a JSON-friendly progress payload for one experiment.

    Args:
        experiment: ORM row or dict with ``id/name/status``.
        runs: list of ORM rows or dicts with run status fields.
    """
    exp_status = str(_value(_field(experiment, "status", "")))
    counts: dict[str, int] = {status.value: 0 for status in RunStatus}
    run_rows: list[dict[str, Any]] = []

    for run in runs:
        status = str(_value(_field(run, "status", RunStatus.PENDING.value)))
        counts[status] = counts.get(status, 0) + 1
        run_rows.append(
            {
                "id": _field(run, "id"),
                "case_id": _field(run, "case_id"),
                "run_kind": str(_value(_field(run, "run_kind", ""))),
                "trial_no": int(_field(run, "trial_no", 0) or 0),
                "status": status,
                "duration_ms": _field(run, "duration_ms"),
                "started_at": _iso(_field(run, "started_at")),
                "finished_at": _iso(_field(run, "finished_at")),
                "error_message": _field(run, "error_message"),
            }
        )

    total = len(runs)
    finished = sum(
        1
        for row in run_rows
        if row["status"] in TERMINAL_RUN_STATUSES
    )
    terminal = exp_status in TERMINAL_EXPERIMENT_STATUSES
    percent = (
        (100.0 if terminal else 0.0)
        if total == 0
        else round(finished / total * 100.0, 1)
    )

    return {
        "experiment_id": _field(experiment, "id"),
        "name": _field(experiment, "name"),
        "status": exp_status,
        "terminal": terminal,
        "total_runs": total,
        "finished_runs": finished,
        "percent": percent,
        "status_counts": counts,
        "runs": run_rows,
    }


__all__ = ["TERMINAL_EXPERIMENT_STATUSES", "TERMINAL_RUN_STATUSES", "build_progress_snapshot"]

"""API v1 experiments endpoints (skeleton)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("")
async def list_experiments() -> list[dict]:
    return []


@router.post("")
async def create_experiment(payload: dict) -> dict:
    return {"id": "stub-experiment-id", "status": "draft", **payload}


@router.get("/{experiment_id}")
async def get_experiment(experiment_id: str) -> dict:
    return {"id": experiment_id}


@router.post("/{experiment_id}/submit")
async def submit_experiment(experiment_id: str) -> dict:
    """Enqueue the experiment for worker execution."""
    return {"experiment_id": experiment_id, "status": "queued"}


@router.get("/{experiment_id}/runs")
async def list_experiment_runs(experiment_id: str) -> list[dict]:
    return []

"""API v1 reports endpoints (skeleton)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("/{experiment_id}")
async def get_experiment_report(experiment_id: str) -> dict:
    return {"experiment_id": experiment_id, "summary": {}, "per_case": []}


@router.get("/regression")
async def list_regressions() -> list[dict]:
    return []


@router.post("/regression/compare")
async def compare_versions(payload: dict) -> dict:
    return {"baseline": payload.get("baseline_version_id"), "status": "unchanged"}

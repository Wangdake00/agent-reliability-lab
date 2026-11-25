"""API v1 test suites endpoints (skeleton)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("")
async def list_suites() -> list[dict]:
    return []


@router.post("")
async def create_suite(payload: dict) -> dict:
    return {"id": "stub-suite-id", **payload}


@router.get("/{suite_id}")
async def get_suite(suite_id: str) -> dict:
    return {"id": suite_id}


@router.get("/{suite_id}/cases")
async def list_suite_cases(suite_id: str) -> list[dict]:
    return []


@router.post("/{suite_id}/cases")
async def create_case(suite_id: str, payload: dict) -> dict:
    return {"id": "stub-case-id", "suite_id": suite_id, **payload}

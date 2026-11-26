"""Test suite / case endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.db.repositories import Repositories
from apps.api.app.core.errors import BizException, BizCode
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session

router = APIRouter()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class TestSuiteCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    version_tag: str = "v1"
    description: str | None = None
    tags: list[str] = Field(default_factory=list)


class TestCaseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=512)
    input: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    description: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_dict(obj: Any) -> dict[str, Any]:
    d = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    for k, v in d.items():
        if hasattr(v, "value") and not isinstance(v, (str, int, float, bool, dict, list, type(None))):
            d[k] = v.value
        if hasattr(v, "isoformat") and not isinstance(v, str):
            d[k] = v.isoformat()
    return d


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("")
async def list_suites(session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    items = await repos.suites.list(limit=200)
    return ok(data=[_to_dict(s) for s in items])


@router.post("")
async def create_suite(payload: TestSuiteCreate, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    obj = await repos.suites.create(**payload.model_dump())
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


@router.get("/{suite_id}")
async def get_suite(suite_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    obj = await repos.suites.get(suite_id)
    if obj is None:
        raise BizException(BizCode.NOT_FOUND, f"suite {suite_id} not found", status_code=404)
    cases = await repos.cases.list_for_suite(suite_id)
    data = {**_to_dict(obj), "cases": [_to_dict(c) for c in cases]}
    return ok(data=data)


@router.post("/{suite_id}/cases")
async def create_case(
    suite_id: str, payload: TestCaseCreate, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    suite = await repos.suites.get(suite_id)
    if suite is None:
        raise BizException(BizCode.NOT_FOUND, f"suite {suite_id} not found", status_code=404)
    obj = await repos.cases.create(suite_id=suite_id, **payload.model_dump())
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


@router.get("/{suite_id}/cases")
async def list_cases(suite_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    suite = await repos.suites.get(suite_id)
    if suite is None:
        raise BizException(BizCode.NOT_FOUND, f"suite {suite_id} not found", status_code=404)
    cases = await repos.cases.list_for_suite(suite_id)
    return ok(data=[_to_dict(c) for c in cases])

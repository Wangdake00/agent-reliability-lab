"""Agent lifecycle endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agentlab.enums import AgentAdapterType
from agentlab.db.repositories import Repositories
from apps.api.app.core.errors import BizException, BizCode
from apps.api.app.core.responses import ok
from apps.api.app.db.session import get_session

router = APIRouter()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class AgentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    adapter_type: AgentAdapterType = AgentAdapterType.LANGGRAPH
    description: str | None = None


class AgentVersionCreate(BaseModel):
    version_tag: str = Field(..., min_length=1, max_length=128)
    graph_config: dict[str, Any] = Field(default_factory=dict)
    git_commit: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_dict(obj: Any) -> dict[str, Any]:
    d = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    # Coerce enums → strings for JSON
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
async def list_agents(session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    items = await repos.agents.list(limit=200)
    return ok(data=[_to_dict(a) for a in items], message="ok")


@router.post("")
async def create_agent(
    payload: AgentCreate, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    obj = await repos.agents.create(**payload.model_dump())
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


@router.get("/{agent_id}")
async def get_agent(agent_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    obj = await repos.agents.get(agent_id)
    if obj is None:
        raise BizException(BizCode.NOT_FOUND, f"agent {agent_id} not found", status_code=404)
    return ok(data=_to_dict(obj))


@router.post("/{agent_id}/versions")
async def create_version(
    agent_id: str, payload: AgentVersionCreate, session: AsyncSession = Depends(get_session)
) -> dict:
    repos = Repositories(session)
    agent = await repos.agents.get(agent_id)
    if agent is None:
        raise BizException(BizCode.NOT_FOUND, f"agent {agent_id} not found", status_code=404)
    obj = await repos.versions.create(agent_id=agent_id, **payload.model_dump())
    await session.commit()
    return ok(data=_to_dict(obj), message="created")


@router.get("/{agent_id}/versions")
async def list_versions(agent_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    repos = Repositories(session)
    items = await repos.versions.list(agent_id=agent_id)
    return ok(data=[_to_dict(v) for v in items])

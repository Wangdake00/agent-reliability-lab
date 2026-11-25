"""API v1 agents endpoints (skeleton)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("")
async def list_agents() -> list[dict]:
    # Phase 1 implementation: query AgentORM from DB
    return []


@router.post("")
async def create_agent(payload: dict) -> dict:
    return {"id": "stub-agent-id", "name": payload.get("name")}


@router.get("/{agent_id}")
async def get_agent(agent_id: str) -> dict:
    return {"id": agent_id}


@router.get("/{agent_id}/versions")
async def list_agent_versions(agent_id: str) -> list[dict]:
    return []


@router.post("/{agent_id}/versions")
async def create_agent_version(agent_id: str, payload: dict) -> dict:
    return {"id": "stub-version-id", "agent_id": agent_id, **payload}

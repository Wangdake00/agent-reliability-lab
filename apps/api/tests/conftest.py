"""Integration-test fixtures for the FastAPI layer.

每个测试使用独立的 async engine / session，并通过 FastAPI 的
``dependency_overrides`` 注入到端点，避免跨事件循环复用连接池。
"""

from __future__ import annotations

import httpx
import pytest
from agentlab.config import get_settings
from agentlab.db.repositories import Repositories
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from apps.api.app.db.session import get_session
from apps.api.app.main import app


@pytest.fixture
async def db_session() -> AsyncSession:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_size=1, max_overflow=0)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as sess:
        try:
            yield sess
            await sess.commit()
        except Exception:
            await sess.rollback()
            raise
    await engine.dispose()


@pytest.fixture
async def repos(db_session: AsyncSession) -> Repositories:
    return Repositories(db_session)


@pytest.fixture
async def client(db_session: AsyncSession):
    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
async def seeded(repos: Repositories) -> dict:
    """One agent + version + suite + case + experiment, flushed to the session."""
    from agentlab.enums import AgentAdapterType

    agent = await repos.agents.create(
        name="api-test-agent", adapter_type=AgentAdapterType.LANGGRAPH
    )
    version = await repos.versions.create(
        agent_id=agent.id, version_tag="v1", graph_config={}
    )
    suite = await repos.suites.create(name="api-test-suite")
    case = await repos.cases.create(
        suite_id=suite.id,
        title="api-case",
        input={"query": "hangzhou"},
        expected={"expected_tools": ["search_pois"], "min_steps": 3, "max_steps": 3},
    )
    experiment = await repos.experiments.create(
        name="api-test-exp",
        agent_id=agent.id,
        agent_version_id=version.id,
        suite_id=suite.id,
        repeat_count=1,
    )
    return {
        "agent": agent,
        "version": version,
        "suite": suite,
        "case": case,
        "experiment": experiment,
    }

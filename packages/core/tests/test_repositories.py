"""Integration tests for the Repository layer — hits real Postgres.

Each test spins up its own async engine + session — no shared connection pool.
Run:  uv run python -m pytest packages/core/tests/test_repositories.py -v
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from agentlab.config import get_settings
from agentlab.enums import AgentAdapterType, ExperimentStatus, RunKind, RunStatus
from agentlab.db.repositories import Repositories


@pytest.fixture
async def db_session() -> AsyncSession:
    """Per-test engine + session.  Independent connection pool = no leaks."""
    settings = get_settings()
    engine = create_async_engine(
        settings.database_url,
        pool_size=1,
        max_overflow=0,
    )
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
def repos(db_session: AsyncSession) -> Repositories:
    return Repositories(db_session)


@pytest.mark.asyncio
async def test_agent_crud(repos: Repositories) -> None:
    a = await repos.agents.create(
        name="agent-foo", adapter_type=AgentAdapterType.LANGGRAPH, description="demo"
    )
    fetched = await repos.agents.get(a.id)
    assert fetched is not None
    assert fetched.name == "agent-foo"
    assert fetched.adapter_type == AgentAdapterType.LANGGRAPH
    assert any(x.id == a.id for x in await repos.agents.list())


@pytest.mark.asyncio
async def test_suite_case_cascade(repos: Repositories) -> None:
    suite = await repos.suites.create(name="suite-bar", version_tag="v1")
    await repos.cases.create(suite_id=suite.id, title="case-1", input={"q": "a"}, expected={})
    await repos.cases.create(suite_id=suite.id, title="case-2", input={"q": "b"}, expected={})
    cases = await repos.cases.list_for_suite(suite.id)
    assert [c.title for c in cases] == ["case-1", "case-2"]


@pytest.mark.asyncio
async def test_experiment_state_machine(repos: Repositories) -> None:
    agent = await repos.agents.create(name="sm-agent", adapter_type=AgentAdapterType.LANGGRAPH)
    version = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
    suite = await repos.suites.create(name="sm-suite")
    exp = await repos.experiments.create(
        name="sm-exp",
        agent_id=agent.id,
        agent_version_id=version.id,
        suite_id=suite.id,
        repeat_count=2,
        enable_mitigation=True,
    )
    assert exp.status == ExperimentStatus.DRAFT
    await repos.experiments.set_status(exp.id, ExperimentStatus.QUEUED)
    await repos.experiments.set_status(exp.id, ExperimentStatus.RUNNING)
    await repos.experiments.set_status(exp.id, ExperimentStatus.COMPLETED)
    refreshed = await repos.experiments.get(exp.id)
    assert refreshed.status == ExperimentStatus.COMPLETED


@pytest.mark.asyncio
async def test_run_dedup_idempotent(repos: Repositories) -> None:
    agent = await repos.agents.create(name="dedup-agent", adapter_type=AgentAdapterType.LANGGRAPH)
    version = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
    suite = await repos.suites.create(name="dedup-suite")
    case = await repos.cases.create(suite_id=suite.id, title="case", input={}, expected={})
    exp = await repos.experiments.create(
        name="dedup-exp", agent_id=agent.id, agent_version_id=version.id, suite_id=suite.id
    )
    dedup = f"{exp.id}_{case.id}_clean_0"
    common = dict(
        experiment_id=exp.id, case_id=case.id,
        run_kind=RunKind.CLEAN, trial_no=0,
        agent_id=agent.id, agent_version_id=version.id,
    )
    r1 = await repos.runs.create_run(**common, dedup_key=dedup)
    r2 = await repos.runs.create_run(**common, dedup_key=dedup)
    assert r1.id == r2.id, "dedup_key must prevent duplicate run rows"


@pytest.mark.asyncio
async def test_run_lifecycle(repos: Repositories) -> None:
    agent = await repos.agents.create(name="life-agent", adapter_type=AgentAdapterType.LANGGRAPH)
    version = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
    suite = await repos.suites.create(name="life-suite")
    case = await repos.cases.create(suite_id=suite.id, title="case", input={}, expected={})
    exp = await repos.experiments.create(
        name="life-exp", agent_id=agent.id, agent_version_id=version.id, suite_id=suite.id
    )
    run = await repos.runs.create_run(
        experiment_id=exp.id, case_id=case.id, run_kind=RunKind.FAULTED, trial_no=0,
        agent_id=agent.id, agent_version_id=version.id, dedup_key=None,
    )
    await repos.runs.set_status(run.id, RunStatus.RUNNING)
    await repos.runs.update_on_complete(
        run.id, thread_id="t-abc", checkpoint_id="cp-xyz",
        trajectory_summary={"nodes": ["a", "b"]},
        input_tokens=100, output_tokens=200, total_cost_usd=0.0012,
    )
    refreshed = await repos.runs.get(run.id)
    assert refreshed.status == RunStatus.COMPLETED
    assert refreshed.thread_id == "t-abc"
    assert refreshed.duration_ms is not None and refreshed.duration_ms >= 0
    assert refreshed.input_tokens == 100
    runs = await repos.runs.list_by_experiment(exp.id)
    assert len(runs) == 1
    statuses = await repos.runs.aggregate_status(exp.id)
    assert statuses["completed"] == 1


@pytest.mark.asyncio
async def test_run_event_log(repos: Repositories) -> None:
    agent = await repos.agents.create(name="ev-agent", adapter_type=AgentAdapterType.LANGGRAPH)
    version = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
    suite = await repos.suites.create(name="ev-suite")
    case = await repos.cases.create(suite_id=suite.id, title="case", input={}, expected={})
    exp = await repos.experiments.create(
        name="ev-exp", agent_id=agent.id, agent_version_id=version.id, suite_id=suite.id
    )
    run = await repos.runs.create_run(
        experiment_id=exp.id, case_id=case.id, run_kind=RunKind.CLEAN, trial_no=0,
        agent_id=agent.id, agent_version_id=version.id,
    )
    await repos.run_events.log(
        run.id, "TOOL_CALL", node_name="research", tool_name="search_pois", call_index=0
    )
    await repos.run_events.log(
        run.id, "TOOL_RESULT", node_name="research", tool_name="search_pois", call_index=0
    )
    events = await repos.run_events.list(run_id=run.id)
    assert len(events) >= 2

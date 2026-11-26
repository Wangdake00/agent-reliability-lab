from __future__ import annotations

from typing import Any, TypedDict

import pytest
from agentlab.enums import ExperimentStatus, RunStatus
from langgraph.graph import END, START, StateGraph


class _DatabaseAgentState(TypedDict, total=False):
    query: str
    trace: list[dict[str, Any]]
    call_count: int
    summary: str


def build_database_test_graph(
    checkpointer: Any | None = None, *, marker: str = "database-real-agent"
) -> Any:
    def run_agent(state: _DatabaseAgentState) -> dict[str, Any]:
        return {
            "summary": marker,
            "trace": [
                *state.get("trace", []),
                {"node": "database_configured_agent", "event": "enter"},
            ],
        }

    builder = StateGraph(_DatabaseAgentState)
    builder.add_node("database_configured_agent", run_agent)
    builder.add_edge(START, "database_configured_agent")
    builder.add_edge("database_configured_agent", END)
    return builder.compile(checkpointer=checkpointer)


@pytest.fixture(autouse=True)
def _isolate_recording_backend(monkeypatch) -> None:
    """Dynamic-loading tests do not depend on the Redis service."""
    from agentlab.recording.response_store import RecordingStore

    from apps.worker.agentlab_worker.tasks import experiment as worker

    monkeypatch.setattr(worker, "_create_recording_store", RecordingStore)


@pytest.fixture(autouse=True)
async def _isolate_worker_database(monkeypatch):
    """Give each test a worker engine owned by its own event loop."""
    from agentlab.config import get_settings
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from apps.api.app.db import session as worker_db_session

    engine = create_async_engine(
        get_settings().database_url, pool_size=1, max_overflow=0
    )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(worker_db_session, "get_session_factory", lambda: factory)
    yield
    await engine.dispose()


@pytest.mark.asyncio
async def test_worker_executes_agent_version_graph_config(repos, seeded) -> None:
    seeded["version"].graph_config = {
        "factory": f"{__name__}:build_database_test_graph",
        "kwargs": {"marker": "selected-by-version"},
    }
    await repos.session.commit()

    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    outcome = await _execute_experiment_async(seeded["experiment"].id)

    assert outcome["status"] == ExperimentStatus.COMPLETED.value
    assert outcome["errors"] == 0
    run = (await repos.runs.list_by_experiment(seeded["experiment"].id))[0]
    assert run.status == RunStatus.COMPLETED
    events = await repos.run_events.list(run_id=run.id, limit=100)
    assert any(
        event.event_type == "node_end"
        and event.node_name == "database_configured_agent"
        for event in events
    )


@pytest.mark.asyncio
async def test_worker_bad_graph_config_fails_run_and_experiment(repos, seeded) -> None:
    seeded["version"].graph_config = {
        "factory": "not_installed_real_agent:build_graph",
    }
    await repos.session.commit()

    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    outcome = await _execute_experiment_async(seeded["experiment"].id)

    assert outcome["status"] == ExperimentStatus.FAILED.value
    assert outcome["errors"] == 1
    run = (await repos.runs.list_by_experiment(seeded["experiment"].id))[0]
    assert run.status == RunStatus.FAILED
    assert "import failed" in run.error_message
    assert "not_installed_real_agent:build_graph" in run.error_message

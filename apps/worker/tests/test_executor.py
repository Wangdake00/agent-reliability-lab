from __future__ import annotations

from typing import Any, TypedDict
from uuid import uuid4

import pytest
from agentlab.models.domain import TestCase as DomainTestCase
from agentlab.recording.replay_policy import ReplayPolicy
from agentlab.recording.response_store import RecordingStore, build_response_key
from agentlab_adapters.langgraph import LangGraphAdapter
from langgraph.graph import END, START, StateGraph

from apps.worker.agentlab_worker.executor import GraphLoadError, get_or_build_graph


class _TestState(TypedDict, total=False):
    query: str
    trace: list[dict[str, Any]]
    call_count: int
    marker: str


def build_test_graph(
    checkpointer: Any | None = None, *, marker: str = "real-agent"
) -> Any:
    def emit_marker(state: _TestState) -> dict[str, Any]:
        return {
            "marker": marker,
            "trace": [*state.get("trace", []), {"node": "configured_agent"}],
        }

    builder = StateGraph(_TestState)
    builder.add_node("configured_agent", emit_marker)
    builder.add_edge(START, "configured_agent")
    builder.add_edge("configured_agent", END)
    return builder.compile(checkpointer=checkpointer)


not_callable = object()


def return_not_graph(checkpointer: Any | None = None) -> object:
    return object()


def failing_factory(checkpointer: Any | None = None) -> Any:
    raise ValueError("factory exploded")


def _config(factory: str | None = None, **kwargs: Any) -> dict[str, Any]:
    if factory is None:
        factory_path = f"{__name__}:build_test_graph"
    elif ":" in factory:
        factory_path = factory
    else:
        factory_path = f"{__name__}:{factory}"
    return {"factory": factory_path, "kwargs": kwargs}


@pytest.mark.asyncio
async def test_configured_graph_executes_kwargs_and_caches_by_version() -> None:
    version_id = uuid4().hex
    config = _config(marker="configured-real-agent")

    graph = get_or_build_graph(version_id, config)
    assert get_or_build_graph(version_id, config) is graph
    assert get_or_build_graph(uuid4().hex, config) is not graph

    case = DomainTestCase(suite_id="suite", title="custom", input={"query": "hello"})
    result = await LangGraphAdapter(graph).run(case, context={"run_kind": "clean"})

    assert result["final_state"]["marker"] == "configured-real-agent"
    assert result["final_state"]["trace"][-1]["node"] == "configured_agent"
    assert result["checkpoint_id"]


@pytest.mark.asyncio
async def test_demo_recording_uses_run_identity_and_replays_from_cache(monkeypatch) -> None:
    from examples.phase0 import demo_agent

    version_id = uuid4().hex
    case_id = uuid4().hex
    experiment_id = uuid4().hex
    store = RecordingStore()
    graph = get_or_build_graph(version_id, {})
    case = DomainTestCase(
        id=case_id, suite_id="suite", title="recording", input={"query": "hangzhou"}
    )
    context = {
        "experiment_id": experiment_id,
        "case_id": case_id,
        "agent_version_id": version_id,
        "run_kind": "clean",
        "recording": store,
    }

    await LangGraphAdapter(graph).run(case, context=context)

    key = build_response_key(
        agent_version_id=version_id,
        case_id=case_id,
        node="research",
        target_kind="tool",
        target_name="search_pois",
        call_args={"query": "hangzhou"},
        call_index=0,
    )
    assert store.lookup(experiment_id, key) is not None
    assert store.lookup(demo_agent.EXPERIMENT_ID, key) is None

    def unexpected_live_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("replay unexpectedly called a live tool")

    monkeypatch.setattr(demo_agent, "search_pois", unexpected_live_call)
    monkeypatch.setattr(demo_agent, "lookup_documents", unexpected_live_call)
    policy = ReplayPolicy(store=store, experiment_id=experiment_id, fault_points=[])
    replay_context = {**context, "run_kind": "faulted", "policy": policy}

    result = await LangGraphAdapter(graph).run(case, context=replay_context)

    assert result["final_state"]["summary"]


def test_empty_config_loads_demo_graph() -> None:
    graph = get_or_build_graph(uuid4().hex, {})
    assert type(graph).__name__ == "CompiledStateGraph"


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ([], "graph_config must be an object"),
        ({"unknown": True}, "unknown graph_config keys"),
        ({"factory": "missing-separator"}, "factory must use"),
        ({"kwargs": []}, "kwargs must be an object"),
        (_config(checkpointer="forbidden"), "checkpointer is managed"),
        ({"factory": "not_installed_agentlab_module:build"}, "import failed"),
        (_config("missing"), "is not callable"),
        (_config("not_callable"), "is not callable"),
        (_config("return_not_graph"), "expected CompiledStateGraph"),
        (_config("failing_factory"), "factory exploded"),
    ],
)
def test_invalid_graph_config_has_clear_error(config: Any, message: str) -> None:
    with pytest.raises(GraphLoadError, match=message):
        get_or_build_graph(uuid4().hex, config)


# ---------------------------------------------------------------------------
# trajectory_summary.final_state (feeds state_equals / state_contains assertions)
# ---------------------------------------------------------------------------


class _SummaryState(TypedDict, total=False):
    query: str
    trace: list[dict[str, Any]]
    call_count: int
    summary: str


def build_summary_graph(checkpointer: Any | None = None) -> Any:
    def produce(state: _SummaryState) -> dict[str, Any]:
        return {
            "summary": "杭州三日游",
            "trace": [
                *state.get("trace", []),
                {"node": "research", "tool": "search_pois", "call_index": 0},
            ],
        }

    builder = StateGraph(_SummaryState)
    builder.add_node("research", produce)
    builder.add_edge(START, "research")
    builder.add_edge("research", END)
    return builder.compile(checkpointer=checkpointer)


class _Row:
    """Minimal ORM-like row: only the attributes the worker reads."""

    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class _FakeRuns:
    def __init__(self) -> None:
        self.completed: dict[str, dict[str, Any]] = {}
        self.metadata: dict[str, dict[str, Any]] = {}

    async def set_status(self, run_id: str, status: Any, error_message: str | None = None) -> None:
        return None

    async def update_metadata(self, run_id: str, **kwargs: Any) -> None:
        self.metadata.setdefault(run_id, {}).update(kwargs)

    async def update_on_complete(self, run_id: str, **kwargs: Any) -> None:
        self.completed[run_id] = kwargs


class _FakeRunEvents:
    def __init__(self) -> None:
        self.logged: list[dict[str, Any]] = []

    async def log(self, run_id: str, event_type: str, **kwargs: Any) -> None:
        self.logged.append({"run_id": run_id, "event_type": event_type, **kwargs})

    async def list(self, run_id: str, limit: int = 1000) -> list[Any]:
        return []


class _FakeScores:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> None:
        self.created.append(kwargs)


class _FakeRepos:
    def __init__(self) -> None:
        self.runs = _FakeRuns()
        self.run_events = _FakeRunEvents()
        self.scores = _FakeScores()


@pytest.mark.asyncio
async def test_trajectory_summary_contains_redacted_final_state() -> None:
    from agentlab.enums import RunKind, RunStatus
    from agentlab.models.domain import TestCaseExpected
    from agentlab.recording.response_store import RecordingStore

    from apps.worker.agentlab_worker.tasks.experiment import _execute_one_run

    repos = _FakeRepos()
    version_id = uuid4().hex
    run_id = uuid4().hex

    run_orm = _Row(
        id=run_id,
        experiment_id="exp-1",
        case_id="case-1",
        run_kind=RunKind.CLEAN,
        agent_id="agent-1",
        agent_version_id=version_id,
        status=RunStatus.COMPLETED,
        duration_ms=12,
        input_tokens=0,
        output_tokens=0,
        total_cost_usd=0.0,
        trajectory_summary={},
        metadata={},
    )
    case_orm = _Row(
        id="case-1",
        suite_id="suite-1",
        title="summary-case",
        input={"query": "hangzhou"},
        expected=TestCaseExpected(),
        tags=[],
        metadata={},
    )
    version_orm = _Row(
        id=version_id,
        agent_id="agent-1",
        version_tag="v1",
        graph_config={"factory": f"{__name__}:build_summary_graph", "kwargs": {}},
    )

    await _execute_one_run(
        repositories=repos,
        run_orm=run_orm,
        case_orm=case_orm,
        agent_version_orm=version_orm,
        fault_plan_orm=None,
        recording_store=RecordingStore(),
        experiment_id="exp-1",
    )

    summary = repos.runs.completed[run_id]["trajectory_summary"]
    assert summary["final_state"]["summary"] == "杭州三日游"
    assert summary["final_state"]["trace"][0]["node"] == "research"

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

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


# ---------------------------------------------------------------------------
# 路线 V: subprocess spawn 模式
# ---------------------------------------------------------------------------


import sys as _sys  # noqa: E402 — 需要 sys.executable
from pathlib import Path as _Path  # noqa: E402


def test_get_runtime_spec_parses_valid_runtime() -> None:
    from apps.worker.agentlab_worker.executor import (
        GraphLoadError,
        RuntimeSpec,
        get_runtime_spec,
    )

    spec = get_runtime_spec(
        "v1",
        {
            "factory": "x:y",
            "runtime": {
                "venv_python": r"C:\proj\.venv\python.exe",
                "cwd": r"C:\proj",
                "env_file": ".env",
                "timeout": 120,
            },
        },
    )
    assert isinstance(spec, RuntimeSpec)
    assert spec.venv_python == r"C:\proj\.venv\python.exe"
    assert spec.cwd == r"C:\proj"
    assert spec.env_file == ".env"
    assert spec.timeout == 120


def test_get_runtime_spec_none_when_absent() -> None:
    from apps.worker.agentlab_worker.executor import get_runtime_spec

    assert get_runtime_spec("v1", None) is None
    assert get_runtime_spec("v1", {"factory": "x:y", "kwargs": {}}) is None
    assert get_runtime_spec("v1", {}) is None


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"runtime": 123}, "runtime must be an object"),
        ({"runtime": {}}, "runtime.venv_python is required"),
        ({"runtime": {"venv_python": 123}}, "venv_python is required"),
        ({"runtime": {"venv_python": "a", "cwd": 1}}, "cwd must be a string"),
        ({"runtime": {"venv_python": "a", "env_file": 1}}, "env_file must be a string"),
        ({"runtime": {"venv_python": "a", "timeout": 0}}, "timeout must be a positive int"),
        ({"unknown": True, "runtime": {"venv_python": "a"}}, "unknown graph_config keys"),
    ],
)
def test_runtime_spec_rejects_invalid_configs(config: Any, message: str) -> None:
    from apps.worker.agentlab_worker.executor import GraphLoadError, get_runtime_spec

    with pytest.raises(GraphLoadError, match=message):
        get_runtime_spec("v1", config)


@pytest.mark.slow
def test_spawn_runner_via_subprocess() -> None:
    """Run demo_agent through a subprocess spawned from AgentLab's own venv.

    This exercises the full spawn path: worker python → subprocess.run →
    target python loads agentlab_runner → agentlab_runner imports the demo
    factory, compiles the graph, streams it, and emits the marker blob.
    """
    from apps.worker.agentlab_worker.executor import RuntimeSpec, spawn_runner

    # test_executor.py lives at apps/worker/tests/ → parents[3] = AgentLab 根
    agentlab_root = _Path(__file__).resolve().parents[3]
    runner_root = agentlab_root / "packages" / "runner"
    assert runner_root.exists(), f"runner root missing: {runner_root}"

    runtime = RuntimeSpec(
        venv_python=_sys.executable,  # AgentLab's own venv — target in this test
        cwd=str(agentlab_root),
        timeout=20,
    )

    result = spawn_runner(
        runtime=runtime,
        factory_path="examples.phase0.demo_agent:build_graph",
        kwargs={},
        case_input={"query": "测评spawn"},
        run_kind="CLEAN",
        run_id="runner-test-1",
        agent_version_id="demo-version",
    )

    assert result["run_id"] == "runner-test-1"
    assert result["checkpoint_id"] is None  # subprocess runner always has no checkpoint_id
    final_state = result["final_state"]
    assert "summary" in final_state
    assert "trace" in final_state
    assert final_state.get("query") == "测评spawn"
    # demo 图会 append trace 条目
    assert len(final_state["trace"]) >= 2


def test_spawn_runner_missing_venv_is_crisp() -> None:
    from apps.worker.agentlab_worker.executor import (
        GraphLoadError,
        RuntimeSpec,
        spawn_runner,
    )

    runtime = RuntimeSpec(
        venv_python=r"C:\nonexistent_proj\.venv\python.exe",
        timeout=10,
    )
    with pytest.raises(GraphLoadError, match="does not exist"):
        spawn_runner(
            runtime=runtime,
            factory_path="x:y",
            kwargs={},
            case_input={},
            run_kind="CLEAN",
            run_id="err-test",
            agent_version_id="v",
        )


@pytest.mark.slow
def test_spawn_runner_factory_import_failure() -> None:
    """runner imports a factory that doesn't exist → success=False → spawn raises."""
    from apps.worker.agentlab_worker.executor import (
        GraphLoadError,
        RuntimeSpec,
        spawn_runner,
    )

    runtime = RuntimeSpec(
        venv_python=_sys.executable,
        cwd=str(_Path(__file__).resolve().parents[3]),
        timeout=10,
    )
    with pytest.raises(GraphLoadError, match="spawn_runner failed") as excinfo:
        spawn_runner(
            runtime=runtime,
            factory_path="nonexistent.pkg:build_graph",
            kwargs={},
            case_input={},
            run_kind="CLEAN",
            run_id="import-fail",
            agent_version_id="v",
        )
    # 错误信息里要包含 runner 真正的异常，而不是笼统 "subprocess failed"
    assert "ImportError" in str(excinfo.value) or "No module named" in str(excinfo.value)

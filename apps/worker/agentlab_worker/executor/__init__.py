"""Dynamic LangGraph loading for worker executions."""

from __future__ import annotations

import importlib
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

_DEFAULT_FACTORY = "examples.phase0.demo_agent:build_graph"
_ALLOWED_CONFIG_KEYS = {"factory", "kwargs"}
_GRAPH_CACHE: dict[str, CompiledStateGraph] = {}


class GraphLoadError(RuntimeError):
    """Raised when an AgentVersion's graph cannot be loaded."""


def _parse_graph_config(
    agent_version_id: str, graph_config: dict[str, Any] | None
) -> tuple[str, str, dict[str, Any], str]:
    config = {} if graph_config is None else graph_config
    if not isinstance(config, dict):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: graph_config must be an object"
        )

    unknown = set(config) - _ALLOWED_CONFIG_KEYS
    if unknown:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: unknown graph_config keys: "
            f"{', '.join(sorted(unknown))}"
        )

    factory_path = config.get("factory", _DEFAULT_FACTORY)
    if not isinstance(factory_path, str) or factory_path.count(":") != 1:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: factory must use 'package.module:callable'"
        )
    factory_path = factory_path.strip()
    module_name, factory_name = factory_path.split(":", 1)
    if not module_name or not factory_name:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: factory must use 'package.module:callable'"
        )

    kwargs = config.get("kwargs", {})
    if not isinstance(kwargs, dict):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: graph_config.kwargs must be an object"
        )
    if "checkpointer" in kwargs:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: checkpointer is managed by the worker"
        )
    return module_name, factory_name, dict(kwargs), factory_path


def get_or_build_graph(
    agent_version_id: str, graph_config: dict[str, Any] | None
) -> CompiledStateGraph:
    """Load and cache the compiled graph configured for one immutable version."""
    cached = _GRAPH_CACHE.get(agent_version_id)
    if cached is not None:
        return cached

    module_name, factory_name, kwargs, factory_path = _parse_graph_config(
        agent_version_id, graph_config
    )
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: import failed for {factory_path}: {exc}"
        ) from exc

    factory = getattr(module, factory_name, None)
    if not callable(factory):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: {factory_path} is not callable"
        )

    try:
        graph = factory(checkpointer=MemorySaver(), **kwargs)
    except Exception as exc:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: factory failed for {factory_path}: {exc}"
        ) from exc
    if not isinstance(graph, CompiledStateGraph):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: {factory_path} returned "
            f"{type(graph).__name__}, expected CompiledStateGraph"
        )

    _GRAPH_CACHE[agent_version_id] = graph
    return graph


__all__ = ["GraphLoadError", "get_or_build_graph"]

"""Dynamic LangGraph loading + subprocess spawn.

Two modes of operation, selected by whether ``graph_config.runtime`` is set:

* **import mode** (existing default) — AgentLab worker imports the target
  factory directly into its own venv and calls ``graph.astream`` in-process.
  This requires the target project's dependencies to be installable inside
  AgentLab's venv.

* **spawn mode** (new) — AgentLab worker spawns the target project's own
  Python interpreter as a subprocess, loads the ``agentlab_runner`` shim
  (from AgentLab's ``packages/runner``, which has **zero** third-party
  deps), and communicates with the runner only via a JSON blob wrapped by
  marker lines on stdout.  The two venvs' dependency pools never touch.

  Required graph_config shape for spawn mode::

      {
        "factory": "app.agents.graph:_build_graph",
        "kwargs": {},
        "runtime": {
          "venv_python": "C:\\...\\target_project\\.venv\\Scripts\\python.exe",
          "cwd":         "C:\\...\\target_project",
          "env_file":    ".env",
          "timeout":     300
        }
      }
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

_DEFAULT_FACTORY = "examples.phase0.demo_agent:build_graph"
_ALLOWED_CONFIG_KEYS = {"factory", "kwargs", "runtime"}
_GRAPH_CACHE: dict[str, CompiledStateGraph] = {}

# Absolute path to the agentlab_runner package root — injected into the
# subprocess's PYTHONPATH so the target venv can ``-m agentlab_runner``
# even though AgentLab's runner code lives in its own repo.
# Layout: <repo>/apps/worker/agentlab_worker/executor/__init__.py
#   parents[0]=agentlab_worker  parents[1]=worker  parents[2]=apps  parents[3]=<repo>
_THIS_DIR = Path(__file__).resolve().parent
_RUNNER_ROOT = (_THIS_DIR.parents[3] / "packages" / "runner").as_posix()


class GraphLoadError(RuntimeError):
    """Raised when an AgentVersion's graph cannot be loaded."""


@dataclasses.dataclass(frozen=True)
class RuntimeSpec:
    """Parsed ``graph_config.runtime`` block."""

    venv_python: str
    cwd: str | None = None
    env_file: str | None = None
    timeout: int = 300


# ---------------------------------------------------------------------------
# graph_config parsing
# ---------------------------------------------------------------------------


def _parse_graph_config(
    agent_version_id: str, graph_config: dict[str, Any] | None
) -> tuple[str, str, dict[str, Any], str, RuntimeSpec | None]:
    """Validate and split graph_config into (module, fn, kwargs, factory_path, runtime)."""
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

    runtime = _parse_runtime(agent_version_id, config.get("runtime"))
    return module_name, factory_name, dict(kwargs), factory_path, runtime


def _parse_runtime(
    agent_version_id: str, raw: Any
) -> RuntimeSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: graph_config.runtime must be an object"
        )
    venv_python = raw.get("venv_python")
    if not isinstance(venv_python, str) or not venv_python.strip():
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: runtime.venv_python is required"
        )
    cwd = raw.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: runtime.cwd must be a string"
        )
    env_file = raw.get("env_file")
    if env_file is not None and not isinstance(env_file, str):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: runtime.env_file must be a string"
        )
    timeout = raw.get("timeout", 300)
    if not isinstance(timeout, int) or timeout <= 0:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: runtime.timeout must be a positive int"
        )
    return RuntimeSpec(
        venv_python=venv_python.strip(),
        cwd=cwd.strip() if isinstance(cwd, str) else None,
        env_file=env_file.strip() if isinstance(env_file, str) else None,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------


def get_runtime_spec(
    agent_version_id: str, graph_config: dict[str, Any] | None
) -> RuntimeSpec | None:
    """Return the parsed runtime spec if spawn mode is requested, else None.

    This is the only function upper layers (experiment.py, LangGraphAdapter)
    need — call ``spawn_runner`` when non-None, otherwise fall back to
    :func:`get_or_build_graph`.
    """
    _, _, _, _, runtime = _parse_graph_config(agent_version_id, graph_config)
    return runtime


def get_or_build_graph(
    agent_version_id: str, graph_config: dict[str, Any] | None
) -> CompiledStateGraph:
    """Load and cache the compiled graph configured for one immutable version.

    **Only valid in import mode** — when ``graph_config.runtime`` is absent.
    Raises :class:`GraphLoadError` if a runtime is configured, because the
    target project's graph must be loaded from its own venv in that case.
    """
    _, _, _, factory_path, runtime = _parse_graph_config(agent_version_id, graph_config)
    if runtime is not None:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: graph_config has runtime; "
            f"call spawn_runner instead of get_or_build_graph"
        )

    cached = _GRAPH_CACHE.get(agent_version_id)
    if cached is not None:
        return cached

    module_name, _, kwargs, _ = _parse_graph_config(agent_version_id, graph_config)[:4]
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: import failed for {factory_path}: {exc}"
        ) from exc

    fn = getattr(module, factory_path.split(":")[-1], None)
    if not callable(fn):
        raise GraphLoadError(
            f"AgentVersion {agent_version_id}: {factory_path} is not callable"
        )

    try:
        graph = fn(checkpointer=MemorySaver(), **kwargs)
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


# ---------------------------------------------------------------------------
# Subprocess spawn (路线 V)
# ---------------------------------------------------------------------------


def spawn_runner(
    *,
    runtime: RuntimeSpec,
    factory_path: str,
    kwargs: dict[str, Any],
    case_input: dict[str, Any],
    run_kind: str,
    run_id: str,
    agent_version_id: str,
    fault_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Spawn ``<runtime.venv_python> -m agentlab_runner ...`` and return its result blob.

    Returns a dict shaped to match what :class:`LangGraphAdapter.run` produces::

        {
            "run_id": str,
            "thread_id": str,
            "checkpoint_id": str | None,   # always None in spawn mode
            "final_state": dict,
            "trajectory":   list[dict],     # runner events (incl. fault audit)
            "fault_summary": dict | None,   # fault_injection summary (non-CLEAN)
        }

    Raises :class:`GraphLoadError` on subprocess failure (non-zero rc, runner
    reports success=False, or stdout missing the marker blob).
    """
    from agentlab_runner.client import RunnerSpawnError, RuntimeSpec as _ClientRuntime
    from agentlab_runner.client import run_in_target_venv

    try:
        blob = run_in_target_venv(
            runtime=_ClientRuntime(
                venv_python=runtime.venv_python,
                cwd=runtime.cwd or "",
                env_file=runtime.env_file or "",
                timeout=runtime.timeout,
            ),
            factory_path=factory_path,
            case_input=case_input,
            run_kind=run_kind,
            run_id=run_id,
            kwargs=kwargs,
            fault_plan=fault_plan,
            thread_id=run_id,
        )
    except RunnerSpawnError as exc:
        raise GraphLoadError(
            f"spawn_runner failed for AgentVersion {agent_version_id}: {exc}"
        ) from exc

    final_state = blob.get("final_state") or {}
    events = blob.get("events") or []
    blob_summary = (blob.get("trajectory_summary") or {}).get("fault_injection")
    return {
        "run_id": blob.get("run_id", run_id),
        "thread_id": blob.get("run_id", run_id),
        "checkpoint_id": None,  # subprocess runner has no checkpoint_id we can read back
        "final_state": final_state,
        "trajectory": events,
        "fault_summary": blob_summary,
    }

__all__ = [
    "GraphLoadError",
    "RuntimeSpec",
    "get_or_build_graph",
    "get_runtime_spec",
    "spawn_runner",
]

"""LangGraph runtime adapter (Phase 0 — real execution).

Implements :class:`AgentAdapter` against a pre-compiled LangGraph
``CompiledStateGraph`` with a checkpointer.  Phase 0 wires up:

    * ``run``       — ``graph.astream`` from scratch, captures the final state
                      and the latest ``checkpoint_id``.
    * ``get_trajectory`` — ``graph.aget_state_history`` for a thread.
    * ``replay``    — resume from a ``checkpoint_id`` on the same thread.
    * ``fork``      — branch a *new* thread off a checkpoint (original thread
                      is never mutated) via ``graph.aupdate_state``.

Fault injection and recording are injected through ``config["configurable"]``
(``fault_hook`` / ``policy`` / ``recording``); the adapter does not import the
demo agent, so it stays reusable for any LangGraph graph.
"""

from __future__ import annotations

import uuid
from typing import Any

# ---------------------------------------------------------------------------
# LangChain 1.5.x / LangChain-Core 1.8.x compatibility shim.
#
# langchain-core 1.8 的 callbacks manager 仍在读取 `langchain.debug`
#（见 langchain_core/globals.py `_get_debug`），但 langchain 顶层包在
# 1.5.x 已移除这个旧属性——import langgraph.astream 时会炸在
# AttributeError: module 'langchain' has no attribute 'debug'。
# 在任何 langgraph/langchain 子模块导入之前显式补上它即可。
# ---------------------------------------------------------------------------
try:
    import langchain as _langchain

    if not hasattr(_langchain, "debug"):
        _langchain.debug = False  # type: ignore[attr-defined]
except Exception:  # pragma: no cover - langchain 没装时静默跳过
    pass

from agentlab.adapters.base import AgentAdapter
from agentlab.engine.langgraph_hooks import LangGraphFaultHook
from agentlab.enums import RunKind, RunStatus
from agentlab.models.domain import Run, TestCase


class LangGraphAdapter(AgentAdapter):
    """Runs and inspects a LangGraph agent."""

    def __init__(
        self,
        graph: Any | None = None,
        *,
        checkpointer: Any | None = None,
        store: Any | None = None,
    ) -> None:
        self._graph = graph
        self._checkpointer = checkpointer
        self._store = store
        # run_id -> thread_id, so get_trajectory(run_id) can resolve the thread.
        self._run_threads: dict[str, str] = {}

    @property
    def adapter_type(self) -> str:
        return "langgraph"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_run(self, context: dict[str, Any]) -> Run:
        return Run(
            experiment_id=context.get("experiment_id", "phase0-exp"),
            case_id=context.get("case_id", "phase0-case"),
            run_kind=RunKind(context.get("run_kind", "clean")),
            agent_id=context.get("agent_id", "demo-agent"),
            agent_version_id=context.get("agent_version_id", "demo-agent-v0"),
            thread_id=context.get("thread_id") or f"thread-{uuid.uuid4().hex[:8]}",
            status=RunStatus.RUNNING,
        )

    def _configurable(self, context: dict[str, Any], run: Run) -> dict[str, Any]:
        cfg: dict[str, Any] = {"thread_id": run.thread_id}
        plan = context.get("fault_plan")
        tool_policy = context.get("tool_policy")
        # 即使没有故障计划，也需要 hook 来执行工具白名单/安全检查。
        if plan is not None or tool_policy is not None:
            cfg["fault_hook"] = LangGraphFaultHook.for_run(
                run, plan, tool_policy=tool_policy
            )
        # Pass-through identity and controlled replay / recording / recovery hooks.
        for key in (
            "experiment_id", "case_id", "agent_id", "agent_version_id",
            "recording", "policy", "recovery", "tool_policy",
        ):
            if context.get(key) is not None:
                cfg[key] = context[key]
        return cfg

    def _require_graph(self) -> Any:
        if self._graph is None:
            raise RuntimeError("LangGraphAdapter requires a pre-built graph.")
        return self._graph

    async def _stream_final(self, config: dict[str, Any], inputs: Any) -> dict[str, Any]:
        """Stream the graph to completion and return the final state values."""
        graph = self._require_graph()
        final: dict[str, Any] = {}
        async for chunk in graph.astream(inputs, config=config, stream_mode="values"):
            if isinstance(chunk, dict):
                final = chunk
        return final

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    async def run(
        self,
        case: TestCase,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        context = context or {}
        run = self._make_run(context)
        self._run_threads[run.id] = run.thread_id
        config = {"configurable": self._configurable(context, run)}

        inputs = case.input if isinstance(case.input, dict) else {"query": str(case.input)}
        inputs.setdefault("trace", [])
        inputs.setdefault("call_count", 0)

        final_state = await self._stream_final(config, inputs)

        graph = self._require_graph()
        state = await graph.aget_state(config)
        checkpoint_id = (
            state.config.get("configurable", {}).get("checkpoint_id")
            if state and state.config else None
        )

        return {
            "run_id": run.id,
            "thread_id": run.thread_id,
            "checkpoint_id": checkpoint_id,
            "final_state": final_state,
            "trajectory": await self.get_trajectory(run.id),
        }

    async def replay(
        self,
        checkpoint_id: str,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resume execution from ``checkpoint_id`` (same thread)."""
        context = context or {}
        thread_id = context.get("thread_id") or f"replay-{uuid.uuid4().hex[:8]}"
        run = self._make_run({**context, "thread_id": thread_id})
        self._run_threads[run.id] = run.thread_id
        configurable = self._configurable(context, run)
        configurable["checkpoint_id"] = checkpoint_id
        config = {"configurable": configurable}

        final_state = await self._stream_final(config, None)
        return {
            "run_id": run.id,
            "thread_id": run.thread_id,
            "checkpoint_id": checkpoint_id,
            "final_state": final_state,
        }

    async def fork(
        self,
        checkpoint_id: str,
        state_patch: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Branch a new thread off ``checkpoint_id`` with a patched state.

        ``aupdate_state`` writes the patched state into the new thread sourced
        from ``checkpoint_id``; the original thread is untouched.
        """
        context = context or {}
        thread_id = context.get("fork_thread_id") or f"fork-{uuid.uuid4().hex[:8]}"
        graph = self._require_graph()

        # 1. Branch: copy the source checkpoint into the new thread + apply patch.
        await graph.aupdate_state(
            {"configurable": {"thread_id": thread_id, "checkpoint_id": checkpoint_id}},
            state_patch,
        )

        # 2. Continue execution on the new thread (fault/recording injected).
        run = self._make_run({**context, "thread_id": thread_id})
        self._run_threads[run.id] = run.thread_id
        config = {"configurable": self._configurable(context, run)}
        final_state = await self._stream_final(config, None)

        return {
            "run_id": run.id,
            "thread_id": run.thread_id,
            "checkpoint_id": checkpoint_id,
            "final_state": final_state,
        }

    async def cancel(self, run_id: str) -> None:
        """Best-effort cancel — MemorySaver runs are synchronous-fast."""
        return None

    async def get_trajectory(self, run_id: str) -> list[dict[str, Any]]:
        """Return the checkpoint history for the run's thread (newest first)."""
        thread_id = self._run_threads.get(run_id)
        if not thread_id:
            return []
        graph = self._require_graph()
        config = {"configurable": {"thread_id": thread_id}}
        history: list[dict[str, Any]] = []
        async for snap in graph.aget_state_history(config):
            history.append({
                "checkpoint_id": snap.config.get("configurable", {}).get("checkpoint_id"),
                "values": snap.values,
                "next": list(snap.next) if snap.next else [],
            })
        return history

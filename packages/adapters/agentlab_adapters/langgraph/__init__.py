"""LangGraph runtime adapter.

Phase 0: **structure only**.  Real LangGraph execution, Checkpoint storage
integration, and event capture land in the tech-validation phase.  This
adapter is the canonical implementation of :class:`AgentAdapter` and the
first one we ship.
"""

from __future__ import annotations

from typing import Any

from agentlab.adapters.base import AgentAdapter
from agentlab.models.domain import TestCase


class LangGraphAdapter(AgentAdapter):
    """Runs and inspects a LangGraph agent.

    The adapter takes a pre-built ``CompiledStateGraph`` (or equivalent) in
    its constructor so users can plug in their own agent definition without
    AgentLab having to import LangGraph up-front.
    """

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

    @property
    def adapter_type(self) -> str:
        return "langgraph"

    # ------------------------------------------------------------------
    # Execution — Phase 0 stubs; real logic comes in tech validation
    # ------------------------------------------------------------------

    async def run(
        self,
        case: TestCase,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute the test case from scratch.

        Phase 0: validates that a graph was provided and returns a skeleton
        result.  Full implementation will stream nodes and capture events.
        """
        if self._graph is None:
            raise RuntimeError("LangGraphAdapter requires a pre-built graph.")

        thread_id = context and context.get("thread_id") or "thread-not-set"
        # Real run() will invoke:
        #   async for event in self._graph.astream(...):
        #       ...
        return {
            "thread_id": thread_id,
            "final_state": {},
            "events": [],
            "checkpoint_id": None,
        }

    async def replay(
        self,
        checkpoint_id: str,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resume execution from ``checkpoint_id``.

        Real implementation uses LangGraph's ``checkpointer.load`` +
        ``graph.astream(..., config=config_with_checkpoint)``.
        """
        return {
            "thread_id": (context or {}).get("thread_id", "replay-thread"),
            "final_state": {},
            "events": [],
        }

    async def fork(
        self,
        checkpoint_id: str,
        state_patch: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Branch a new session off ``checkpoint_id`` with a patched state.

        Forking is what makes the "replay with fault injection" experiment
        pattern work — we create a *new* thread so the original session is
        never mutated.
        """
        forked_thread_id = (context or {}).get("fork_thread_id") or f"fork-{checkpoint_id[:8]}"
        return {
            "thread_id": forked_thread_id,
            "final_state": {},
            "events": [],
        }

    async def cancel(self, run_id: str) -> None:
        """Best-effort cancel — real implementation sends LangGraph interrupt signal."""
        pass

    async def get_trajectory(self, run_id: str) -> list[dict[str, Any]]:
        """Return the event history for a run.

        Real implementation pulls from the checkpointer's checkpoint history
        for ``run_id`` / thread.
        """
        return []

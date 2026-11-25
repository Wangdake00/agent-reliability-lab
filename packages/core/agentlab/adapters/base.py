"""Agent Adapter interface.

Every runtime (LangGraph, HTTP-based agents, MCP, ...) must implement this
abstract contract so that the orchestrator can run experiments uniformly.

The contract is deliberately small — run / replay / fork / cancel / trajectory.
All the heavy lifting (fault injection, recording, scoring) happens **outside**
the adapter, so adapters stay thin.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from agentlab.models.domain import TestCase


class AgentAdapter(ABC):
    """Unified interface for running and inspecting an agent.

    Implementations must be safe to call concurrently from the worker pool.
    """

    @property
    @abstractmethod
    def adapter_type(self) -> str:
        """Return the adapter discriminator — e.g. ``"langgraph"``."""

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    @abstractmethod
    async def run(
        self,
        case: TestCase,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a test case from scratch.

        Returns a dict with at least:
            * ``thread_id``: session identifier
            * ``final_state``: final agent state
            * ``events``: list of event dicts consumed by the runner
        """

    @abstractmethod
    async def replay(
        self,
        checkpoint_id: str,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resume execution from a previously captured checkpoint."""

    @abstractmethod
    async def fork(
        self,
        checkpoint_id: str,
        state_patch: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a new branch starting from ``checkpoint_id`` with a patched state.

        The original session must **not** be mutated.
        """

    @abstractmethod
    async def cancel(self, run_id: str) -> None:
        """Best-effort cancellation of a in-progress run."""

    @abstractmethod
    async def get_trajectory(self, run_id: str) -> list[dict[str, Any]]:
        """Return the full execution trajectory for ``run_id``."""

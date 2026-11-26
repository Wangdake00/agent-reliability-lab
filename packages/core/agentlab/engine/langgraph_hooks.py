"""LangGraph node-level fault injection hook (self-built).

Why self-built (per the reference list):
    AgentCheck injects faults by hooking **MCP tool responses**.  LangGraph
    has no equivalent built-in fault hook, so AgentLab wraps each node's
    model/tool call sites and consults :class:`FaultInjectionEngine` before
    the real call goes out.

Integration contract (Phase 0 fills the LangGraph side):
    * ``LangGraphAdapter`` constructs a :class:`RunCallTracker` +
      :class:`LangGraphFaultHook` for each run.
    * While streaming the graph, every model invocation and tool invocation
      calls ``hook.on_model_call(...)`` / ``hook.on_tool_call(...)`` **before**
      the real call.  If an :class:`InjectedFault` is returned, the adapter
      surfaces it (raise / return empty / return bad output) instead of
      calling the real model/tool.
    * ``call_index`` is maintained **per (node, target)** so that
      ``FaultSpec.target.call_index`` maps to the Nth matching call — this is
      the "node + tool + call_index" three-level selection from AgentCheck.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agentlab.engine.fault_injection import (
    CallContext,
    FaultInjectionEngine,
    FaultRunState,
    InjectedFault,
)
from agentlab.enums import EventType, FaultLayer
from agentlab.models.domain import Run, RunEvent

if TYPE_CHECKING:
    from agentlab.models.domain import FaultPlan


# ---------------------------------------------------------------------------
# Per-run call tracker
# ---------------------------------------------------------------------------

@dataclass
class RunCallTracker:
    """Maintains monotonic call_index counters for a single run.

    A counter is keyed by ``(node, target_kind, target_name)`` so that
    ``call_index=0`` always means "the first matching call within this run".
    """

    run_id: str
    _counters: dict[tuple[str, str, str], int] = field(default_factory=dict)

    def next_call_index(self, node: str | None, kind: str, name: str) -> int:
        key = (node or "-", kind, name)
        idx = self._counters.get(key, 0)
        self._counters[key] = idx + 1
        return idx

    @staticmethod
    def digest_args(args: Any) -> str:
        """Stable short hash of call args — used for audit and cache keys."""
        import json

        canonical = json.dumps(args, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Hook
# ---------------------------------------------------------------------------

@dataclass
class LangGraphFaultHook:
    """Bridges LangGraph node execution to :class:`FaultInjectionEngine`.

    The hook does **not** know about LangGraph internals — it exposes two
    async callbacks that the adapter calls from inside its node wrappers.
    Keeping LangGraph out of this module avoids a hard import dependency and
    makes the hook unit-testable with plain fake callables.

    ``tool_policy`` 是可选的实验级工具白名单：工具调用在故障决策之前先做
    安全检查，避免评测过程触发真实写操作。
    """

    engine: FaultInjectionEngine
    run_state: FaultRunState
    tracker: RunCallTracker
    run: Run
    tool_policy: Any | None = None

    async def on_model_call(
        self,
        *,
        node: str | None,
        model: str,
        args: Any,
    ) -> tuple[InjectedFault | None, RunEvent | None]:
        """Called before a model invocation inside a node."""
        ctx = CallContext(
            layer=FaultLayer.MODEL,
            node=node,
            model=model,
            thread_id=self.run.thread_id,
            call_index=self.tracker.next_call_index(node, "model", model),
        )
        return await self.engine.apply(
            ctx, self.run_state, self.run.id,
            request_digest=self.tracker.digest_args(args),
        )

    async def on_tool_call(
        self,
        *,
        node: str | None,
        tool: str,
        args: Any,
    ) -> tuple[InjectedFault | None, RunEvent | None]:
        """Called before a tool invocation inside a node.

        工具白名单在故障引擎之前执行：被拒绝的调用直接抛出
        :class:`ToolNotAllowedError`，不会被故障注入掩盖。
        """
        if self.tool_policy is not None:
            self.tool_policy.check(tool)
        ctx = CallContext(
            layer=FaultLayer.TOOL,
            node=node,
            tool=tool,
            thread_id=self.run.thread_id,
            call_index=self.tracker.next_call_index(node, "tool", tool),
        )
        return await self.engine.apply(
            ctx, self.run_state, self.run.id,
            request_digest=self.tracker.digest_args(args),
        )

    async def on_retrieval_call(
        self,
        *,
        node: str | None,
        index: str,
        query: Any,
    ) -> tuple[InjectedFault | None, RunEvent | None]:
        """Called before a retrieval / vector-search call inside a node."""
        ctx = CallContext(
            layer=FaultLayer.RETRIEVAL,
            node=node,
            index=index,
            thread_id=self.run.thread_id,
            call_index=self.tracker.next_call_index(node, "retrieval", index),
        )
        return await self.engine.apply(
            ctx, self.run_state, self.run.id,
            request_digest=self.tracker.digest_args({"query": query}),
        )

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def for_run(
        cls,
        run: Run,
        plan: "FaultPlan | None",
        tool_policy: Any | None = None,
    ) -> "LangGraphFaultHook":
        """Build a fresh hook for one run."""
        return cls(
            engine=FaultInjectionEngine(plan),
            run_state=FaultRunState(),
            tracker=RunCallTracker(run_id=run.id),
            run=run,
            tool_policy=tool_policy,
        )


def build_node_start_event(run_id: str, node: str) -> RunEvent:
    """Convenience builder for a NODE_START audit event."""
    return RunEvent(
        run_id=run_id,
        event_type=EventType.NODE_START,
        node_name=node,
        payload={"phase": "fault_hook_attached"},
    )

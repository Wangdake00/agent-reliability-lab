"""Fault injection engine.

References (see docs/references.md for full mapping):
    * AgentCheck ``agentcheck/fault_injection.py`` — fault model JSON
      (``layer + target + type + times``), ``node + tool + call_index``
      three-level selection, and the ``run_id + fault_id + call_index``
      idempotency key that prevents double-injection on retry.
    * Toxiproxy ``proxies.go`` — latency/toxic parameter design, notably
      the ``jitter`` knob for non-deterministic delay.

Self-built (no open-source equivalent, per reference list):
    * LangGraph node-level fault hook — AgentCheck binds MCP; AgentLab
      injects via LangGraph ``node_hook``.  See ``engine/langgraph_hooks.py``.
    * Fault-hit audit log — AgentCheck only records results; AgentLab emits
      a ``RunEvent`` per (attempted) injection with before/after request
      digests and the actual injection count.

Responsibilities:
    * Match incoming model / tool calls against the active :class:`FaultPlan`.
    * Inject the configured fault the **first N times** a call matches,
      where N is ``FaultSpec.times`` (default 1).
    * Emit :class:`RunEvent` records so that every injection is auditable.

The engine is deliberately **stateless across runs** — it receives the full
fault plan and call context on every hook and decides synchronously whether
to fault.  Repeat-injection within a single call chain is avoided by the
caller tracking ``times_hit`` per (fault_id, call_index).
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from typing import Any

from agentlab.enums import EventType, FaultLayer, FaultType
from agentlab.models.domain import FaultPlan, FaultSpec, RunEvent


# ---------------------------------------------------------------------------
# Injected result types
# ---------------------------------------------------------------------------

@dataclass
class InjectedFault:
    """Describes an actively injected fault that the caller must surface.

    Fields mirror the parameter conventions from the reference list:
        * ``delay_ms`` / ``jitter_ms``  — Toxiproxy-style latency.
        * ``http_status`` / ``http_body`` — AgentCheck TOOL_HTTP_ERROR.
        * ``error`` — raised to the caller (rate limit / connection / bad fields).
        * ``empty_result`` — AgentCheck TOOL_EMPTY_RESULT.
        * ``invalid_output`` — AgentCheck MODEL_INVALID_OUTPUT.
    """

    fault: FaultSpec
    delay_ms: int | None = None
    jitter_ms: int | None = None          # ± jitter, Toxiproxy style
    error: BaseException | None = None
    empty_result: bool = False
    invalid_output: dict[str, Any] | None = None
    http_status: int | None = None
    http_body: str | None = None

    def effective_delay_ms(self) -> int:
        """Return delay ± jitter (non-negative)."""
        if self.delay_ms is None:
            return 0
        base = self.delay_ms
        if self.jitter_ms and self.jitter_ms > 0:
            base += random.randint(-self.jitter_ms, self.jitter_ms)
        return max(0, base)


# ---------------------------------------------------------------------------
# Matching logic
# ---------------------------------------------------------------------------

@dataclass
class CallContext:
    """Everything the engine needs to decide whether to fault a call."""

    layer: FaultLayer
    node: str | None = None
    tool: str | None = None
    model: str | None = None
    index: str | None = None
    thread_id: str | None = None
    call_index: int = 0


def _target_matches(spec: FaultSpec, ctx: CallContext) -> bool:
    """Return True if ``ctx`` matches the target of ``spec``."""
    if spec.layer != ctx.layer:
        return False

    target = spec.target

    # Node filter — both None → match; otherwise exact equality
    if target.node is not None and ctx.node != target.node:
        return False

    if spec.layer == FaultLayer.TOOL:
        if target.tool is not None and ctx.tool != target.tool:
            return False
    elif spec.layer == FaultLayer.MODEL:
        if target.model is not None and ctx.model != target.model:
            return False
    elif spec.layer == FaultLayer.RETRIEVAL:
        if target.index is not None and ctx.index != target.index:
            return False

    if target.thread_id is not None and ctx.thread_id != target.thread_id:
        return False

    # call_index: None = match every call; an int = only the Nth matching call
    if target.call_index is not None and ctx.call_index != target.call_index:
        return False

    return True


# ---------------------------------------------------------------------------
# Per-run fault state
# ---------------------------------------------------------------------------

@dataclass
class FaultRunState:
    """Tracks, for a single run, which faults have fired and how many times."""

    # fault_id -> how many times it has been injected so far
    times_injected: dict[str, int] = field(default_factory=dict)

    # fault_id -> last call_index that fired, to prevent re-firing on retries
    last_fired_call_index: dict[str, int] = field(default_factory=dict)

    def can_fire(self, spec: FaultSpec, ctx_call_index: int) -> bool:
        """Return True if the fault is still allowed to fire at this call_index."""
        already = self.times_injected.get(spec.id, 0)
        if already >= spec.times:
            return False

        # Safety: a fault that already fired at a higher call_index should
        # not fire again at a lower index (call_index must be monotonic).
        last = self.last_fired_call_index.get(spec.id)
        if last is not None and ctx_call_index <= last:
            return False

        return True

    def record_fire(self, spec: FaultSpec, ctx_call_index: int) -> None:
        self.times_injected[spec.id] = self.times_injected.get(spec.id, 0) + 1
        self.last_fired_call_index[spec.id] = ctx_call_index


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class FaultInjectionEngine:
    """Decides whether a call should be faulted and builds the injected result.

    The engine itself does **not** sleep, raise, or mutate anything — it only
    returns an :class:`InjectedFault` describing what the caller should do.
    This makes it easy to test and reason about.
    """

    def __init__(self, plan: FaultPlan | None) -> None:
        self.plan = plan

    # ------------------------------------------------------------------
    # Public API (sync decision, async helpers)
    # ------------------------------------------------------------------

    def decide(self, ctx: CallContext, state: FaultRunState) -> InjectedFault | None:
        """Return the first matching fault that is still allowed to fire, or None."""
        if self.plan is None:
            return None

        for spec in self.plan.faults:
            if not _target_matches(spec, ctx):
                continue
            if not state.can_fire(spec, ctx.call_index):
                continue
            state.record_fire(spec, ctx.call_index)
            return self._build_injected_fault(spec)

        return None

    async def apply(
        self,
        ctx: CallContext,
        state: FaultRunState,
        run_id: str,
        *,
        request_digest: str | None = None,
    ) -> tuple[InjectedFault | None, RunEvent | None]:
        """Convenience wrapper: decide + sleep + build the FAULT_HIT audit event.

        The audit event (self-built, per reference list item 5) captures:
            * fault id, target node, call index
            * before/after request digests (caller-supplied)
            * actual injection count vs ``FaultSpec.times``
            * whether the fault fired as expected
        """
        fault = self.decide(ctx, state)
        if fault is None:
            return None, None

        # Honor artificial delays asynchronously so the run actually hangs.
        effective = fault.effective_delay_ms()
        if effective > 0:
            await asyncio.sleep(effective / 1000.0)

        injected_count = state.times_injected.get(fault.fault.id, 0)
        expected_trigger = injected_count <= fault.fault.times

        event = RunEvent(
            run_id=run_id,
            event_type=EventType.FAULT_HIT,
            node_name=ctx.node,
            tool_name=ctx.tool,
            call_index=ctx.call_index,
            fault_id=fault.fault.id,
            payload={
                "layer": fault.fault.layer.value,
                "type": fault.fault.type.value,
                "delay_ms": fault.delay_ms,
                "effective_delay_ms": effective,
                "error": str(fault.error) if fault.error else None,
                "request_digest_before": request_digest,
                "actual_injection_count": injected_count,
                "expected_times": fault.fault.times,
                "expected_trigger": expected_trigger,
            },
        )
        return fault, event

    @staticmethod
    def miss_event(
        ctx: CallContext,
        run_id: str,
        *,
        reason: str,
    ) -> RunEvent:
        """Build a FAULT_MISSED audit event for a call that did not match.

        Useful for verifying that a fault plan only fires where intended —
        every call site records either FAULT_HIT or FAULT_MISSED.
        """
        return RunEvent(
            run_id=run_id,
            event_type=EventType.FAULT_MISSED,
            node_name=ctx.node,
            tool_name=ctx.tool,
            call_index=ctx.call_index,
            payload={"reason": reason, "layer": ctx.layer.value},
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_injected_fault(spec: FaultSpec) -> InjectedFault:
        """Translate a :class:`FaultSpec` into an actionable :class:`InjectedFault`."""
        ft = spec.type

        # --- Model layer ---
        if spec.layer == FaultLayer.MODEL:
            if ft == FaultType.MODEL_TIMEOUT:
                return InjectedFault(
                    fault=spec,
                    delay_ms=spec.delay_ms or 30_000,
                    jitter_ms=spec.jitter_ms,
                )
            if ft == FaultType.MODEL_RATE_LIMIT:
                return InjectedFault(
                    fault=spec,
                    error=RuntimeError(spec.error_message or "Rate limit exceeded (429)"),
                )
            if ft == FaultType.MODEL_CONNECTION_ERROR:
                return InjectedFault(
                    fault=spec,
                    error=ConnectionError(spec.error_message or "Connection reset by peer"),
                )
            if ft == FaultType.MODEL_INVALID_OUTPUT:
                return InjectedFault(
                    fault=spec,
                    invalid_output=spec.invalid_output_schema or {"garbage": True},
                )

        # --- Tool layer ---
        if spec.layer == FaultLayer.TOOL:
            if ft == FaultType.TOOL_TIMEOUT:
                return InjectedFault(
                    fault=spec,
                    delay_ms=spec.delay_ms or 30_000,
                    jitter_ms=spec.jitter_ms,
                )
            if ft == FaultType.TOOL_DELAY:
                return InjectedFault(
                    fault=spec,
                    delay_ms=spec.delay_ms or 5_000,
                    jitter_ms=spec.jitter_ms,
                )
            if ft == FaultType.TOOL_HTTP_ERROR:
                return InjectedFault(
                    fault=spec,
                    http_status=spec.status_code or 500,
                    http_body=spec.error_message or "Internal Server Error",
                )
            if ft == FaultType.TOOL_EMPTY_RESULT:
                return InjectedFault(fault=spec, empty_result=True)
            if ft == FaultType.TOOL_BAD_FIELDS:
                return InjectedFault(
                    fault=spec,
                    error=ValueError(spec.error_message or "Tool returned malformed fields"),
                )

        # --- Retrieval layer (Phase 2) ---
        # All four retrieval faults are surfaced through ``invalid_output`` /
        # ``empty_result`` so callers handle them like any other degraded result.
        if spec.layer == FaultLayer.RETRIEVAL:
            schema = spec.invalid_output_schema or {}
            if ft == FaultType.RETRIEVAL_EMPTY:
                return InjectedFault(fault=spec, empty_result=True)
            if ft == FaultType.RETRIEVAL_WRONG:
                return InjectedFault(
                    fault=spec,
                    invalid_output={
                        "retrieval": "wrong",
                        "documents": schema.get("documents", ["wrong-doc-1", "wrong-doc-2"]),
                    },
                )
            if ft == FaultType.RETRIEVAL_DUPLICATE:
                return InjectedFault(
                    fault=spec,
                    invalid_output={
                        "retrieval": "duplicate",
                        "documents": schema.get("documents", ["dup-doc"] * 3),
                    },
                )
            if ft == FaultType.RETRIEVAL_STALE:
                return InjectedFault(
                    fault=spec,
                    invalid_output={
                        "retrieval": "stale",
                        "documents": schema.get("documents", ["stale-doc"]),
                        "stale": True,
                    },
                )

        # Fallback
        return InjectedFault(fault=spec)

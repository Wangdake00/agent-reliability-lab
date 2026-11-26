"""Controlled replay policy — the ``cache → fault → live`` state machine.

Reference: AgentCheck ``agentcheck/cache.py`` — after a cache hit reaches
the fault point, execution must branch: return the fault result, then switch
to live (real) execution for everything after the divergence point.

Why this matters:
    LangGraph Replay/Fork re-runs all nodes after the checkpoint.  Without a
    policy, model/tool calls past the fault point would either (a) all come
    from the CLEAN cache — hiding the agent's recovery behaviour, or
    (b) all go live — making pre-fault trajectory non-deterministic.
    The policy pins the pre-fault segment to the cache, lets the fault
    engine own the fault point, and frees everything after to run live.

Phases of a FAULTED / MITIGATED run:
    1. ``CACHE``  — up to (but not including) the fault point: serve
       :class:`RecordedResponse` from the store; never call the real API.
    2. ``FAULT``  — at the fault point: let :class:`FaultInjectionEngine`
       decide; if it fires, return the injected result.
    3. ``LIVE``   — after the fault point (post-divergence): call the real
       model/tool (or a configured Mock).  This is where the agent's
       recovery strategy actually gets exercised.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

from agentlab.engine.fault_injection import InjectedFault
from agentlab.enums import FaultLayer
from agentlab.recording.response_store import RecordedResponse, RecordingStore
from agentlab.recording.checkpoint_binding import CheckpointBoundKey


class ReplayPhase(str, Enum):
    """Which source supplies the response for the current call."""

    CACHE = "cache"     # pre-fault: deterministic recorded response
    FAULT = "fault"     # at the fault point: fault injection engine
    LIVE = "live"       # post-fault: real (or mocked) execution


@dataclass
class ReplayDecision:
    """The outcome of consulting the policy for one call site."""

    phase: ReplayPhase
    cached: RecordedResponse | None = None
    injected: InjectedFault | None = None
    # whether the agent is allowed to proceed to live execution after this call
    branch_to_live: bool = False
    reason: str = ""


@dataclass
class ReplayPolicy:
    """Encodes the cache → fault → live transition for a single run.

    The policy is constructed per run with the list of fault targets that
    define where the "fault point" is.  Once any fault target is reached
    (by node + call_index), the policy flips to LIVE for the rest of the run.
    """

    store: RecordingStore
    experiment_id: str
    # (node, target_kind, target_name, call_index) tuples that mark fault points
    fault_points: list[tuple[str | None, str, str, int]] = field(default_factory=list)
    _fault_triggered: bool = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def decide(
        self,
        *,
        node: str | None,
        target_kind: Literal["model", "tool", "retrieval"],
        target_name: str,
        call_index: int,
        cache_key: str,
        injected: InjectedFault | None,
    ) -> ReplayDecision:
        """Decide the response source for one call.

        Order of precedence:
            1. If we're already past a fault point → LIVE (branch_to_live=True).
            2. If this call sits on a configured fault point → FAULT.
            3. Otherwise → CACHE (hit required; a miss is an error because
               the pre-fault segment must be fully recorded by the CLEAN run).
        """
        # Already branched? Everything from here is live.
        if self._fault_triggered:
            return ReplayDecision(
                phase=ReplayPhase.LIVE,
                branch_to_live=True,
                reason="post-divergence: live execution",
            )

        is_fault_point = (node, target_kind, target_name, call_index) in self.fault_points

        if is_fault_point:
            self._fault_triggered = True
            if injected is not None:
                return ReplayDecision(
                    phase=ReplayPhase.FAULT,
                    injected=injected,
                    branch_to_live=True,
                    reason="fault point reached: fault injected, branching live",
                )
            # Fault point but engine decided not to fire (e.g. times exhausted):
            # fall through to cache, but still branch live after.
            cached = self.store.lookup(self.experiment_id, cache_key)
            return ReplayDecision(
                phase=ReplayPhase.CACHE,
                cached=cached,
                branch_to_live=True,
                reason="fault point reached but no injection; serving cache then branching live",
            )

        # Pre-fault: must be a cache hit
        cached = self.store.lookup(self.experiment_id, cache_key)
        if cached is None:
            # This indicates the CLEAN run did not record this call — a bug.
            return ReplayDecision(
                phase=ReplayPhase.LIVE,
                branch_to_live=True,
                reason="cache miss before fault point (clean recording incomplete)",
            )
        return ReplayDecision(
            phase=ReplayPhase.CACHE,
            cached=cached,
            reason="pre-fault cache hit",
        )

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    @classmethod
    def from_fault_targets(
        cls,
        store: RecordingStore,
        experiment_id: str,
        targets: list[CheckpointBoundKey],
    ) -> "ReplayPolicy":
        """Build fault points from a list of checkpoint-bound target keys."""
        fault_points = [
            (t.node, t.target_kind, t.target_name, t.call_index) for t in targets
        ]
        return cls(store=store, experiment_id=experiment_id, fault_points=fault_points)

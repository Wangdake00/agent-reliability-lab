"""Bind recorded responses to LangGraph checkpoints (self-built).

Reference list self-built item 2:
    LangGraph Replay re-runs nodes after the checkpoint; model/tool calls
    return fresh results.  To keep the **pre-fault trajectory byte-identical**
    across replays, AgentLab stores each recorded response together with the
    checkpoint that was current when the call happened, and looks up by
    ``thread_id + checkpoint_id + node + target + args_hash + call_index``.

This binding is what makes "replay from checkpoint X" deterministic:
without it, replaying the same thread from a different checkpoint could
serve a response recorded under a different state.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class CheckpointBoundKey:
    """A response cache key that includes the LangGraph checkpoint context."""

    thread_id: str
    checkpoint_id: str | None       # None = before first checkpoint (initial state)
    node: str | None
    target_kind: Literal["model", "tool"]
    target_name: str
    args_hash: str
    call_index: int

    def to_cache_key(self) -> str:
        """Serialize to the string key used by :class:`RecordingStore`."""
        cp = self.checkpoint_id or "initial"
        node = self.node or "-"
        return (
            f"{self.thread_id}:{cp}:{node}:"
            f"{self.target_kind}:{self.target_name}:{self.args_hash}:{self.call_index}"
        )

    @classmethod
    def build(
        cls,
        *,
        thread_id: str,
        checkpoint_id: str | None,
        node: str | None,
        target_kind: Literal["model", "tool"],
        target_name: str,
        call_args: Any,
        call_index: int,
    ) -> "CheckpointBoundKey":
        return cls(
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            node=node,
            target_kind=target_kind,
            target_name=target_name,
            args_hash=_hash_args(call_args),
            call_index=call_index,
        )


def _hash_args(call_args: Any) -> str:
    canonical = json.dumps(call_args, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Trajectory consistency check
# ---------------------------------------------------------------------------

def trajectories_match(
    clean_events: list[dict[str, Any]],
    replay_events: list[dict[str, Any]],
    *,
    up_to_fault: bool = True,
) -> bool:
    """Verify that a replay's pre-fault trajectory matches the CLEAN run.

    Reference: AgentLab acceptance criterion "故障点之前的轨迹保持一致".
    Compares (node, tool, call_index, args_hash) tuples; returns True iff
    they are identical (optionally only up to the first FAULT_HIT event).
    """
    def _signature(events: list[dict[str, Any]]) -> list[tuple]:
        sig: list[tuple] = []
        for ev in events:
            et = ev.get("event_type")
            if et in ("tool_call", "model_request"):
                sig.append((
                    ev.get("node_name"),
                    ev.get("tool_name") or ev.get("model"),
                    ev.get("call_index"),
                    (ev.get("payload") or {}).get("args_hash"),
                ))
            if up_to_fault and et == "fault_hit":
                break
        return sig

    return _signature(clean_events) == _signature(replay_events)

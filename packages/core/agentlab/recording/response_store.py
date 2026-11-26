"""Response recording & replay.

References (see docs/references.md):
    * AgentCheck ``agentcheck/cache.py`` — cache key design
      ``agent_version + case_id + node + tool/model + normalized_args_hash
      + call_index`` and the post-fault branch logic ``cache → fault → live``.
      Reused directly here (key format is identical).
    * langchain-ai/langgraph ``checkpoint/memory.py`` + ``postgres.py`` —
      LangGraph stores checkpoints keyed by ``thread_id + checkpoint_id``.

Self-built (no open-source equivalent):
    * LangGraph Replay re-runs nodes after the checkpoint, so model/tool
      calls return **fresh** results.  AgentLab binds each recorded response
      to a checkpoint (see ``recording/checkpoint_binding.py``) so that
      pre-fault responses are deterministic even across replays.

Responsibilities:
    * Cache every model/tool response during a CLEAN run, keyed by
      ``(agent_version, case, node, target, normalized_args_hash, call_index)``.
    * Serve cached responses on subsequent runs (FAULTED / MITIGATED) up to
      the fault point, then hand control back to real execution or the
      fault injection engine (the ``cache → fault → live`` policy lives in
      ``recording/replay_policy.py``).

This is the "controlled replay" mechanism that makes experiments
deterministic — it sits between the adapter's call hooks and the real
model/tool invocations.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class RecordedResponse:
    """One cached response — stored either in-memory or in a persistent store."""

    key: str
    target: str                       # e.g. "model:gpt-4o" or "tool:search_pois"
    node: str | None
    call_index: int
    call_args_hash: str
    response_json: str
    recorded_at: str                  # ISO timestamp
    source: Literal["clean", "manual"] = "clean"


@dataclass
class RecordingStore:
    """In-memory response store.

    In production this should be backed by Redis (fast, keyed) or PostgreSQL
    JSONB (queryable, durable).  For phase 0 / early phase 1, the in-memory
    dict is enough to validate the approach.
    """

    # experiment_id -> list of responses
    _store: dict[str, list[RecordedResponse]] = field(default_factory=dict)

    def _responses(self, experiment_id: str) -> dict[str, RecordedResponse]:
        return {r.key: r for r in self._store.get(experiment_id, [])}

    def record(
        self,
        experiment_id: str,
        response: RecordedResponse,
    ) -> None:
        """Save or overwrite a recorded response."""
        bucket = self._store.setdefault(experiment_id, [])
        # overwrite same key
        for i, existing in enumerate(bucket):
            if existing.key == response.key:
                bucket[i] = response
                return
        bucket.append(response)

    def lookup(
        self,
        experiment_id: str,
        key: str,
    ) -> RecordedResponse | None:
        return self._responses(experiment_id).get(key)

    def clear(self, experiment_id: str) -> None:
        self._store.pop(experiment_id, None)


# ---------------------------------------------------------------------------
# Cache key construction
# ---------------------------------------------------------------------------

def build_response_key(
    *,
    agent_version_id: str,
    case_id: str,
    node: str | None,
    target_kind: Literal["model", "tool", "retrieval"],
    target_name: str,
    call_args: Any,
    call_index: int,
) -> str:
    """Build a deterministic cache key.

    The key is designed so that two calls with semantically equivalent args
    (after JSON-normalisation) map to the same entry.
    """
    # Normalise args to a canonical JSON form
    args_json = json.dumps(call_args, sort_keys=True, default=str)
    args_hash = hashlib.sha256(args_json.encode()).hexdigest()[:16]

    node_part = node or "-"
    return (
        f"{agent_version_id}:{case_id}:{node_part}:"
        f"{target_kind}:{target_name}:{args_hash}:{call_index}"
    )


def hash_args(call_args: Any) -> str:
    """Small convenience for callers that only need the args hash."""
    args_json = json.dumps(call_args, sort_keys=True, default=str)
    return hashlib.sha256(args_json.encode()).hexdigest()[:16]

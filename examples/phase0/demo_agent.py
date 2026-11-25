"""Phase 0 demo agent — a 3-node LangGraph travel planner.

Graph:  planner -> research (calls ``search_pois``) -> summarizer

The ``search_pois`` tool is a deterministic fake (no network, <1 ms) so the
verification scripts are hermetic.  Tool calls are routed through:

    * ``fault_hook``   — :class:`LangGraphFaultHook`, injects delays / errors
    * ``policy``       — :class:`ReplayPolicy`, the cache -> fault -> live
                         state machine (only present on FAULTED runs)
    * ``recording``    — :class:`RecordingStore`, populated on the CLEAN run

These are injected via ``config["configurable"]`` by ``LangGraphAdapter``; the
nodes read them back so the adapter stays framework-agnostic.

Every tool call appends a trace entry ``{node, tool, args, call_index}`` to
state.  Because these fields are deterministic, the CLEAN and FAULTED runs
produce byte-identical traces up to the fault point — the property that
``verify_04`` checks.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from agentlab.engine.fault_injection import InjectedFault
from agentlab.recording.replay_policy import ReplayPhase, ReplayPolicy
from agentlab.recording.response_store import (
    RecordedResponse,
    RecordingStore,
    build_response_key,
    hash_args,
)

# Fixed identity for cache keys so CLEAN and FAULTED runs share a store bucket.
AGENT_VERSION_ID = "demo-agent-v0"
CASE_ID = "phase0-case"
EXPERIMENT_ID = "phase0-exp"


# ---------------------------------------------------------------------------
# State + tool
# ---------------------------------------------------------------------------


class TravelState(TypedDict):
    query: str
    plan: list[str]
    pois: list[str]
    summary: str
    trace: list[dict[str, Any]]
    call_count: int


def search_pois(query: str) -> list[str]:
    """Deterministic, network-free tool."""
    return [f"poi-A-{query}", f"poi-B-{query}", f"poi-C-{query}"]


# ---------------------------------------------------------------------------
# Tool-call orchestration:  cache -> fault -> live
# ---------------------------------------------------------------------------


def _trace_entry(node: str, tool: str, args: dict[str, Any], call_index: int) -> dict[str, Any]:
    return {"node": node, "tool": tool, "args": args, "call_index": call_index}


def _record_response(
    store: RecordingStore, node: str, tool: str, args: dict[str, Any],
    call_index: int, result: Any,
) -> None:
    key = build_response_key(
        agent_version_id=AGENT_VERSION_ID, case_id=CASE_ID, node=node,
        target_kind="tool", target_name=tool, call_args=args, call_index=call_index,
    )
    store.record(
        EXPERIMENT_ID,
        RecordedResponse(
            key=key, target=f"tool:{tool}", node=node, call_index=call_index,
            call_args_hash=hash_args(args), response_json=json.dumps(result),
            recorded_at=datetime.now(timezone.utc).isoformat(), source="clean",
        ),
    )


def _apply_fault(fault: InjectedFault, fallback: Any) -> Any:
    """Translate an injected fault into the value the tool should return."""
    if getattr(fault, "empty_result", False):
        return []
    if getattr(fault, "invalid_output", None) is not None:
        return fault.invalid_output
    if getattr(fault, "error", None) is not None:
        raise fault.error
    # delay-only fault (timeout / delay): hang already happened in hook.apply();
    # return the real result so the run still completes and timing is observable.
    return fallback


async def invoke_tool(
    *,
    node: str,
    tool: str,
    args: dict[str, Any],
    call_index: int,
    hook: Any | None = None,
    policy: ReplayPolicy | None = None,
    recording: RecordingStore | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Call a tool under the cache -> fault -> live policy.

    Returns ``(result, trace_entry)``.  The trace entry is identical in shape
    regardless of source, which is what makes pre-fault byte-level comparison
    possible.
    """
    entry = _trace_entry(node, tool, args, call_index)

    # 1. Fault hook — apply() sleeps for delay faults, so a timeout really hangs.
    injected = None
    if hook is not None:
        injected, _event = await hook.on_tool_call(node=node, tool=tool, args=args)

    # 2. Controlled replay (FAULTED runs): policy decides the source.
    if policy is not None:
        key = build_response_key(
            agent_version_id=AGENT_VERSION_ID, case_id=CASE_ID, node=node,
            target_kind="tool", target_name=tool, call_args=args, call_index=call_index,
        )
        decision = policy.decide(
            node=node, target_kind="tool", target_name=tool,
            call_index=call_index, cache_key=key, injected=injected,
        )
        if decision.phase == ReplayPhase.CACHE and decision.cached is not None:
            return json.loads(decision.cached.response_json), entry
        if decision.phase == ReplayPhase.FAULT:
            fallback = (
                json.loads(decision.cached.response_json) if decision.cached else None
            )
            return _apply_fault(injected, fallback or search_pois(args["query"])), entry
        # LIVE (post-divergence)
        return search_pois(args["query"]), entry

    # 3. CLEAN run: live call + record for later replay.
    result = search_pois(args["query"])
    if recording is not None:
        _record_response(recording, node, tool, args, call_index, result)
    return result, entry


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------


async def planner(state: TravelState, config: Any) -> dict[str, Any]:
    trace = list(state.get("trace", []))
    trace.append({"node": "planner", "event": "enter"})
    return {"plan": ["search_pois", "summarize"], "trace": trace}


async def research(state: TravelState, config: Any) -> dict[str, Any]:
    cfg = (config or {}).get("configurable", {})
    base = state.get("call_count", 0)
    trace = list(state.get("trace", []))
    pois: list[str] = []
    # Two tool calls (call_index 0 and 1) so a fault can target the *second*
    # call and leave a real pre-fault segment to compare byte-for-byte.
    for offset, suffix in enumerate(["", "-food"]):
        ci = base + offset
        args = {"query": f"{state['query']}{suffix}"}
        result, entry = await invoke_tool(
            node="research", tool="search_pois", args=args, call_index=ci,
            hook=cfg.get("fault_hook"), policy=cfg.get("policy"),
            recording=cfg.get("recording"),
        )
        pois.extend(result)
        trace.append(entry)
    return {"pois": pois, "trace": trace, "call_count": base + 2}


async def summarizer(state: TravelState, config: Any) -> dict[str, Any]:
    trace = list(state.get("trace", []))
    trace.append({"node": "summarizer", "event": "enter"})
    pois = state.get("pois", [])
    summary = (
        f"Found {len(pois)} POIs for '{state['query']}': "
        + ", ".join(pois)
    )
    return {"summary": summary, "trace": trace}


# ---------------------------------------------------------------------------
# Graph factory
# ---------------------------------------------------------------------------


def build_graph(checkpointer: Any | None = None) -> Any:
    """Compile the demo graph with an in-memory checkpointer by default."""
    builder = StateGraph(TravelState)
    builder.add_node("planner", planner)
    builder.add_node("research", research)
    builder.add_node("summarizer", summarizer)
    builder.add_edge(START, "planner")
    builder.add_edge("planner", "research")
    builder.add_edge("research", "summarizer")
    builder.add_edge("summarizer", END)
    return builder.compile(checkpointer=checkpointer or MemorySaver())

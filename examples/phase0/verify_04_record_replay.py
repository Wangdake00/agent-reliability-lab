"""0.4 — Record on CLEAN, replay on FAULTED; pre-fault trajectory is byte-identical.

Flow:
    1. CLEAN run     — no fault, no policy.  Every search_pois result is recorded
                       in a shared RecordingStore.
    2. FAULTED run   — same store + a ReplayPolicy whose fault point is the
                       *second* search_pois call (call_index=1) + a fault plan
                       that injects TOOL_EMPTY_RESULT there.
                       Pre-fault calls (call_index=0) are served from cache;
                       the fault point returns []; post-fault runs live.

Acceptance:
    * The tool-call trajectory (node + tool + args + call_index) of CLEAN and
      FAULTED is byte-identical up to (and including) the fault point.
    * The run *results* diverge at the fault point (CLEAN: 6 POIs, FAULTED: 3),
      proving the fault actually changed behaviour while the trajectory stayed
      deterministic.

Run:  uv run python -m examples.phase0.verify_04_record_replay
"""

from __future__ import annotations

import asyncio
import json

from agentlab.enums import FaultLayer, FaultType
from agentlab.models.domain import FaultPlan, FaultSpec, FaultTarget
from agentlab.recording.response_store import RecordingStore
from agentlab_adapters.langgraph import LangGraphAdapter

from examples.phase0._common import make_case
from examples.phase0.demo_agent import EXPERIMENT_ID, build_graph
from agentlab.recording.replay_policy import ReplayPolicy


def _faulted_plan() -> FaultPlan:
    spec = FaultSpec(
        layer=FaultLayer.TOOL,
        type=FaultType.TOOL_EMPTY_RESULT,
        target=FaultTarget(tool="search_pois", call_index=1),
        times=1,
    )
    return FaultPlan(name="empty-second-search-pois", faults=[spec])


async def main() -> None:
    case = make_case(query="hangzhou")
    store = RecordingStore()

    # --- 1. CLEAN run: record every tool response ---
    clean = LangGraphAdapter(build_graph())
    clean_res = await clean.run(
        case, context={"run_kind": "clean", "recording": store}
    )
    clean_trace = clean_res["final_state"]["trace"]
    clean_pois = clean_res["final_state"]["pois"]
    print(f"CLEAN   : {len(clean_trace)} trace entries, {len(clean_pois)} POIs")
    assert len(clean_pois) == 6, "CLEAN should collect 6 POIs (2 calls x 3)"

    # --- 2. FAULTED run: cache -> fault(empty) -> live, fault point = call_index 1 ---
    policy = ReplayPolicy(
        store=store,
        experiment_id=EXPERIMENT_ID,
        fault_points=[("research", "tool", "search_pois", 1)],
    )
    faulted = LangGraphAdapter(build_graph())
    faulted_res = await faulted.run(
        case,
        context={
            "run_kind": "faulted",
            "fault_plan": _faulted_plan(),
            "policy": policy,
            "recording": store,
        },
    )
    faulted_trace = faulted_res["final_state"]["trace"]
    faulted_pois = faulted_res["final_state"]["pois"]
    print(f"FAULTED : {len(faulted_trace)} trace entries, {len(faulted_pois)} POIs")

    # --- 3. Trajectory is byte-identical up to the fault point ---
    # Locate the fault point in the trace (first tool call with call_index == 1).
    fault_idx = next(
        i for i, e in enumerate(faulted_trace)
        if e.get("tool") == "search_pois" and e.get("call_index") == 1
    )
    clean_prefix = clean_trace[: fault_idx + 1]
    faulted_prefix = faulted_trace[: fault_idx + 1]
    clean_blob = json.dumps(clean_prefix, sort_keys=True)
    faulted_blob = json.dumps(faulted_prefix, sort_keys=True)
    print(f"fault point at trace index {fault_idx}")
    print("CLEAN prefix  :", clean_blob)
    print("FAULTED prefix:", faulted_blob)
    assert clean_blob == faulted_blob, (
        "pre-fault trajectory diverged!\n"
        f"  CLEAN  : {clean_blob}\n  FAULTED: {faulted_blob}"
    )

    # --- 4. Results diverge at the fault point (fault actually did something) ---
    assert len(faulted_pois) == 3, (
        f"FAULTED should have 3 POIs (second call emptied), got {len(faulted_pois)}"
    )
    assert faulted_pois != clean_pois, "FAULTED result should differ from CLEAN"
    # The pre-fault call (call_index 0) is served from cache → identical result.
    assert faulted_pois[:3] == clean_pois[:3], "pre-fault cached result mismatch"
    print("pre-fault cached POIs identical:", faulted_pois[:3] == clean_pois[:3])

    # --- 5. Policy flipped to LIVE only after the fault point ---
    assert policy._fault_triggered is True, "policy did not register the fault point"

    print("VERIFY_04 PASS")


if __name__ == "__main__":
    asyncio.run(main())

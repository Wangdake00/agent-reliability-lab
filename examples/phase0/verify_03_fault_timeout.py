"""0.3 — Inject an 8s timeout on the FIRST search_pois call; verify timing.

Acceptance (from IMPLEMENTATION_PLAN.md):
    * With the fault: wall-clock duration in [7.5s, 8.5s].
    * Without the fault: duration < 0.5s.
    * ``times=1`` fires exactly once (a second matching call would not re-fire).

The 8s hang happens inside ``FaultInjectionEngine.apply`` (asyncio.sleep), so
no real network or model is involved — the demo tool itself is <1ms.

Run:  uv run python -m examples.phase0.verify_03_fault_timeout
"""

from __future__ import annotations

import asyncio
import time

from agentlab.enums import FaultLayer, FaultType
from agentlab.models.domain import FaultPlan, FaultSpec, FaultTarget
from agentlab_adapters.langgraph import LangGraphAdapter

from examples.phase0._common import make_case
from examples.phase0.demo_agent import build_graph


def _timeout_plan(delay_ms: int = 8000) -> FaultPlan:
    spec = FaultSpec(
        layer=FaultLayer.TOOL,
        type=FaultType.TOOL_TIMEOUT,
        target=FaultTarget(tool="search_pois", call_index=0),
        delay_ms=delay_ms,
        times=1,
    )
    return FaultPlan(name="first-search-pois-timeout", faults=[spec])


async def _timed_run(adapter: LangGraphAdapter, case, fault_plan) -> tuple[float, dict]:
    start = time.perf_counter()
    result = await adapter.run(
        case, context={"run_kind": "faulted" if fault_plan else "clean", "fault_plan": fault_plan}
    )
    elapsed = time.perf_counter() - start
    return elapsed, result


async def main() -> None:
    case = make_case(query="chengdu")

    # --- Baseline: no fault ---
    adapter_clean = LangGraphAdapter(build_graph())
    clean_t, clean_res = await _timed_run(adapter_clean, case, None)
    print(f"CLEAN   : {clean_t:.3f}s, pois={len(clean_res['final_state']['pois'])}")
    assert clean_t < 0.5, f"clean run too slow: {clean_t:.3f}s"

    # --- Faulted: 8s timeout on the first search_pois call ---
    adapter_fault = LangGraphAdapter(build_graph())
    fault_t, fault_res = await _timed_run(adapter_fault, case, _timeout_plan(8000))
    print(f"FAULTED : {fault_t:.3f}s, pois={len(fault_res['final_state']['pois'])}")
    assert 7.5 <= fault_t <= 8.5, (
        f"expected 7.5-8.5s (one 8s injection), got {fault_t:.3f}s"
    )

    # times=1 guarantee: a graph that calls search_pois twice would only hang
    # once.  Verify the engine contract directly with the same plan.
    from agentlab.engine.fault_injection import (
        CallContext,
        FaultInjectionEngine,
        FaultRunState,
    )

    plan = _timeout_plan(10)
    engine = FaultInjectionEngine(plan)
    state = FaultRunState()
    hits = 0
    for i in range(4):
        ctx = CallContext(layer=FaultLayer.TOOL, tool="search_pois", call_index=i)
        if engine.decide(ctx, state) is not None:
            hits += 1
    assert hits == 1, f"times=1 fired {hits} times (expected 1)"
    print("times=1 engine contract: fired exactly once across 4 calls: OK")

    print("VERIFY_03 PASS")


if __name__ == "__main__":
    asyncio.run(main())

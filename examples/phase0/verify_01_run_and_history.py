"""0.1 — LangGraphAdapter executes the graph and exposes checkpoint history.

Run:  uv run python -m examples.phase0.verify_01_run_and_history
"""

from __future__ import annotations

import asyncio

from agentlab_adapters.langgraph import LangGraphAdapter

from examples.phase0._common import make_case, node_sequence
from examples.phase0.demo_agent import build_graph


async def main() -> None:
    graph = build_graph()
    adapter = LangGraphAdapter(graph)
    case = make_case()

    result = await adapter.run(case, context={"run_kind": "clean"})

    final_state = result["final_state"]
    assert final_state["summary"], "final summary is empty"
    assert len(final_state["pois"]) == 6, f"expected 6 POIs (2 calls x 3), got {final_state['pois']}"
    assert result["thread_id"], "thread_id missing"
    assert result["checkpoint_id"], "checkpoint_id missing"

    trajectory = result["trajectory"]
    assert trajectory, "trajectory is empty"
    nodes = node_sequence(trajectory)
    print("node sequence:", nodes)
    for required in ("planner", "research", "summarizer"):
        assert required in nodes, f"node {required!r} missing from trajectory"

    # get_trajectory(run_id) must agree with the run result
    again = await adapter.get_trajectory(result["run_id"])
    assert len(again) == len(trajectory), "get_trajectory(run_id) mismatch"

    print("thread_id    :", result["thread_id"])
    print("checkpoint_id:", result["checkpoint_id"])
    print("num checkpoints:", len(trajectory))
    print("VERIFY_01 PASS")


if __name__ == "__main__":
    asyncio.run(main())

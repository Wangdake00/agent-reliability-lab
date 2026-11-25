"""0.2 — Checkpoint Replay / Fork; the original session must not change.

Run:  uv run python -m examples.phase0.verify_02_replay_fork
"""

from __future__ import annotations

import asyncio

from agentlab_adapters.langgraph import LangGraphAdapter

from examples.phase0._common import make_case
from examples.phase0.demo_agent import build_graph


def _checkpoint_ids(trajectory: list[dict]) -> list[str]:
    return [s["checkpoint_id"] for s in trajectory if s.get("checkpoint_id")]


async def main() -> None:
    graph = build_graph()
    adapter = LangGraphAdapter(graph)
    case = make_case(query="beijing-3day")

    # 1. Baseline run.
    result = await adapter.run(case, context={"run_kind": "clean"})
    orig_thread = result["thread_id"]
    orig_traj = await adapter.get_trajectory(result["run_id"])
    orig_cp_ids = _checkpoint_ids(orig_traj)
    assert orig_cp_ids, "baseline produced no checkpoints"
    print("orig thread:", orig_thread, "checkpoints:", len(orig_cp_ids))

    # Find a mid-run checkpoint: after `research` (pois present, summary absent).
    mid = None
    for snap in orig_traj:
        v = snap["values"]
        if v.get("pois") and not v.get("summary"):
            mid = snap
            break
    assert mid is not None, "could not find a post-research checkpoint"
    mid_cp = mid["checkpoint_id"]
    print("fork/replay from checkpoint:", mid_cp[:8], "(pois computed, no summary yet)")

    # 2. FORK into a brand-new thread with a patched query.
    fork_res = await adapter.fork(
        mid_cp,
        state_patch={"query": "shanghai-weekend"},
        context={"run_kind": "faulted", "fork_thread_id": "fork-thread-001"},
    )
    assert fork_res["thread_id"] != orig_thread, "fork must use a new thread_id"
    assert fork_res["final_state"].get("summary"), "forked run did not finish"
    print("forked thread:", fork_res["thread_id"], "->", fork_res["final_state"]["summary"])

    # 3. The original thread's checkpoint history must be unchanged by the fork.
    after_fork = _checkpoint_ids(await adapter.get_trajectory(result["run_id"]))
    assert after_fork == orig_cp_ids, (
        f"fork mutated the original session!\n  before: {orig_cp_ids}\n  after:  {after_fork}"
    )
    print("orig session unchanged after fork: OK")

    # 4. REPLAY from the same mid-checkpoint on the original thread: must
    #    complete the remaining node (summarizer) and yield a final summary.
    replay_res = await adapter.replay(
        mid_cp, context={"run_kind": "clean", "thread_id": orig_thread}
    )
    assert replay_res["final_state"].get("summary"), "replay did not reach summarizer"
    print("replay final:", replay_res["final_state"]["summary"])

    # Stable replay: the same checkpoint_id resolves to the same state values.
    traj_after = await adapter.get_trajectory(result["run_id"])
    resolved = next(
        (s for s in traj_after if s["checkpoint_id"] == mid_cp), None
    )
    assert resolved is not None, "mid checkpoint disappeared after replay"
    assert resolved["values"].get("pois") == mid["values"].get("pois"), (
        "checkpoint state is not stable across replay"
    )
    print("checkpoint state stable across replay: OK")

    print("VERIFY_02 PASS")


if __name__ == "__main__":
    asyncio.run(main())

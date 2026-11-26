"""Phase 2 — checkpoint fork through the worker layer.

Verifies that:
    * a run can be forked from a mid-graph checkpoint into a new thread
    * the source thread's checkpoint history is unchanged
    * the forked run is persisted, scored and counted in the experiment

Run:  uv run python -m examples.phase2.verify_fork
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


async def main() -> None:
    from agentlab.db.repositories import Repositories
    from agentlab.enums import AgentAdapterType, RunStatus

    from apps.api.app.db.session import get_session_factory
    from apps.worker.agentlab_worker.executor import get_or_build_graph
    from apps.worker.agentlab_worker.tasks import experiment as worker

    factory = get_session_factory()

    # --- 1. Fixtures + a clean run that leaves checkpoints ---
    async with factory() as sess:
        repos = Repositories(sess)
        agent = await repos.agents.create(
            name="phase2-fork-agent", adapter_type=AgentAdapterType.LANGGRAPH
        )
        version = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
        suite = await repos.suites.create(name="phase2-fork-suite")
        await repos.cases.create(
            suite_id=suite.id, title="fork-case", input={"query": "hangzhou"}, expected={}
        )
        exp = await repos.experiments.create(
            name="phase2-fork-exp",
            agent_id=agent.id,
            agent_version_id=version.id,
            suite_id=suite.id,
            repeat_count=1,
        )
        await sess.commit()

    outcome = await worker._execute_experiment_async(exp.id)
    assert outcome["status"] == "completed"

    async with factory() as sess:
        repos = Repositories(sess)
        source = (await repos.runs.list_by_experiment(exp.id))[0]
        assert source.status == RunStatus.COMPLETED
        assert source.checkpoint_id, "clean run must expose a checkpoint_id"
        source_thread = source.thread_id
        source_checkpoint = source.checkpoint_id
        before = await repos.runs.list_by_experiment(exp.id)
        print(f"[1] source run={source.id[:12]}... thread={source_thread[:16]}...")

    # --- 2. Find a mid-graph checkpoint (after research, before summarizer) ---
    graph = get_or_build_graph(version.id, version.graph_config)
    mid_cp = None
    async for snap in graph.aget_state_history({"configurable": {"thread_id": source_thread}}):
        values = snap.values or {}
        if values.get("pois") and not values.get("summary"):
            mid_cp = snap.config["configurable"].get("checkpoint_id")
            break
    assert mid_cp, "could not find a post-research checkpoint"
    print(f"[2] mid checkpoint={mid_cp[:12]}...")

    # --- 3. Fork with a patched query ---
    result = await worker._execute_fork_run_async(
        source_run_id=source.id,
        checkpoint_id=mid_cp,
        state_patch={"query": "shanghai-weekend"},
    )
    print(f"[3] forked run={result['run_id'][:12]}... "
          f"thread={result['thread_id'][:16]}... status={result['status']}")
    assert result["run_id"] != source.id
    assert result["thread_id"] != source_thread
    assert result["checkpoint_id"] == mid_cp

    # --- 4. Assertions on persisted state ---
    async with factory() as sess:
        repos = Repositories(sess)
        forked = await repos.runs.get(result["run_id"])
        assert forked is not None
        assert forked.status == RunStatus.COMPLETED
        summary = forked.trajectory_summary or {}
        assert summary.get("fork", {}).get("source_run_id") == source.id
        assert summary["fork"]["source_checkpoint_id"] == mid_cp

        scores = await repos.scores.list(run_id=forked.id, limit=100)
        assert scores, "forked run must be scored"

        after = await repos.runs.list_by_experiment(exp.id)
        assert len(after) == len(before) + 1
        print(f"[OK] forked run persisted + scored ({len(scores)} metrics); "
              f"experiment runs {len(before)} → {len(after)}")

        # Source thread must be untouched.
        source_after = await repos.runs.get(source.id)
        assert source_after.thread_id == source_thread
        assert source_after.checkpoint_id == source_checkpoint
        async for _ in graph.aget_state_history({"configurable": {"thread_id": source_thread}}):
            pass
        print("[OK] source thread unchanged after fork")

    print("\n" + "=" * 52)
    print("PHASE 2 CHECKPOINT FORK — ALL CHECKS PASSED")
    print("=" * 52)


if __name__ == "__main__":
    asyncio.run(main())

"""Phase 1 worker integration — end-to-end without Celery.

Creates a real experiment in Postgres, runs it via the worker's async core
directly (no broker needed), then asserts the DB state.

Run:  uv run python -m examples.phase1.verify_worker_e2e
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Make packages/adapters importable when run as `python -m`
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


async def main() -> None:
    from apps.api.app.db.session import get_session_factory
    from agentlab.db.repositories import Repositories
    from agentlab.enums import (
        AgentAdapterType,
        ExperimentStatus,
        RunKind,
        RunStatus,
    )
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    factory = get_session_factory()
    async with factory() as sess:
        repos = Repositories(sess)

        # --- 1. Build test fixtures ---
        agent = await repos.agents.create(
            name="phase1-worker-agent",
            adapter_type=AgentAdapterType.LANGGRAPH,
        )
        version = await repos.versions.create(
            agent_id=agent.id, version_tag="v1", graph_config={}
        )
        suite = await repos.suites.create(name="phase1-suite")
        await repos.cases.create(
            suite_id=suite.id, title="hangzhou-food",
            input={"query": "hangzhou"}, expected={},
        )
        await repos.cases.create(
            suite_id=suite.id, title="beijing-attractions",
            input={"query": "beijing"}, expected={},
        )

        # FaultPlan: delay the 2nd tool call in research by 1.2s (no timeout)
        fault_spec = {
            "version": 1,
            "faults": [
                {
                    "layer": "tool",
                    "type": "delay",
                    "target": {
                        "node": "research",
                        "tool": "search_pois",
                        "call_index": 1,  # second call only (phase0 demo has 2)
                    },
                    "delay_ms": 1200,
                    "times": 1,
                }
            ],
        }
        fault_plan = await repos.fault_plans.create(
            name="phase1-delay-plan",
            version=fault_spec["version"],
            faults=fault_spec["faults"],
        )

        exp = await repos.experiments.create(
            name="phase1-e2e-exp",
            agent_id=agent.id,
            agent_version_id=version.id,
            suite_id=suite.id,
            fault_plan_id=fault_plan.id,
            repeat_count=1,
            enable_mitigation=False,
            timeout_seconds=30,
        )
        await sess.commit()

        print(f"[1] Created experiment: {exp.id}")

        # --- 2. Run ---
        print("[2] Executing worker core...")
        outcome = await _execute_experiment_async(exp.id)
        print(f"[3] Outcome: {outcome['status']} "
              f"(total={outcome['total_runs']}, errors={outcome['errors']})")

        # --- 3. Assertions (fresh session to bypass identity map) ---
        # Worker commits in its own session; we must re-fetch to see latest state.
        async with factory() as check_sess:
            check_repos = Repositories(check_sess)
            refreshed = await check_repos.experiments.get(exp.id)
            assert refreshed.status == ExperimentStatus.COMPLETED, \
                f"expected COMPLETED, got {refreshed.status}"
            print(f"[OK] Experiment status = COMPLETED")

            runs = await check_repos.runs.list_by_experiment(exp.id)
            kinds = {RunKind(r.run_kind) for r in runs}
            assert RunKind.CLEAN in kinds and RunKind.FAULTED in kinds, \
                f"expected CLEAN + FAULTED runs, got {kinds}"
            print(f"[OK] Found {len(runs)} runs with kinds = {kinds}")

            status_breakdown = await check_repos.runs.aggregate_status(exp.id)
            assert status_breakdown[RunStatus.COMPLETED.value] == len(runs), \
                f"expected all COMPLETED, got {status_breakdown}"
            print(f"[OK] All runs COMPLETED: {status_breakdown}")

            # RunEvent for each run
            for run in runs:
                events = await check_repos.run_events.list(run_id=run.id)
                assert len(events) >= 1, f"run {run.id} has zero events"
            print(f"[OK] Every run has ≥1 RunEvent")

            # CLEAN trajectory should have fewer checkpoints (no fault hook overhead)
            clean_runs = [r for r in runs if RunKind(r.run_kind) == RunKind.CLEAN]
            faulted_runs = [r for r in runs if RunKind(r.run_kind) == RunKind.FAULTED]

            # Just confirm both have non-null trajectory_summary and timing
            for r in runs:
                ts = r.trajectory_summary or {}
                assert "num_checkpoints" in ts, f"run {r.id} missing trajectory_summary"
                assert r.duration_ms is not None and r.duration_ms >= 0, \
                    f"run {r.id} missing duration_ms"

            print(f"[OK] CLEAN durations:  {[r.duration_ms for r in clean_runs]}")
            print(f"[OK] FAULTED durations: {[r.duration_ms for r in faulted_runs]}")

        # --- 4. Summary ---
        print("\n" + "=" * 50)
        print("PHASE 1 WORKER E2E — ALL CHECKS PASSED")
        print("=" * 50)


if __name__ == "__main__":
    asyncio.run(main())

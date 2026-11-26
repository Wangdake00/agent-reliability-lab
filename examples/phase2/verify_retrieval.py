"""Phase 2 — retrieval-layer fault (empty index) end-to-end.

The demo agent performs one retrieval call (``poi_index``) before its tool
calls.  This script injects ``retrieval.empty`` at that call:

    * CLEAN     completes with documents.
    * FAULTED   completes but the empty retrieval propagates (wrong conclusion).
    * MITIGATED retries the retrieval and recovers.

Run:  uv run python -m examples.phase2.verify_retrieval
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
    from agentlab.enums import AgentAdapterType, RunKind, RunStatus

    from apps.api.app.db.session import get_session_factory
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    factory = get_session_factory()

    async with factory() as sess:
        repos = Repositories(sess)
        agent = await repos.agents.create(
            name="phase2-retrieval-agent", adapter_type=AgentAdapterType.LANGGRAPH
        )
        version = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
        suite = await repos.suites.create(name="phase2-retrieval-suite")
        await repos.cases.create(
            suite_id=suite.id,
            title="retrieval-case",
            input={"query": "hangzhou"},
            expected={"final_status": "completed"},
        )
        plan = await repos.fault_plans.create(
            name="phase2-retrieval-empty",
            version=1,
            faults=[{
                "layer": "retrieval",
                "type": "empty",
                "target": {
                    "node": "research", "index": "poi_index", "call_index": 0,
                },
                "times": 1,
            }],
        )
        exp = await repos.experiments.create(
            name="phase2-retrieval-exp",
            agent_id=agent.id,
            agent_version_id=version.id,
            suite_id=suite.id,
            fault_plan_id=plan.id,
            repeat_count=1,
            enable_mitigation=True,
        )
        await sess.commit()
        print(f"[1] experiment={exp.id}")

    outcome = await _execute_experiment_async(exp.id)
    print(f"[2] done total={outcome['total_runs']} errors={outcome['errors']} "
          f"recovery_rate={outcome['metrics']['fault_recovery_rate']} "
          f"propagation_rate={outcome['metrics']['fault_propagation_rate']}")

    async with factory() as sess:
        repos = Repositories(sess)
        runs = await repos.runs.list_by_experiment(exp.id)
        by_kind = {RunKind(r.run_kind): r for r in runs}

        clean = by_kind[RunKind.CLEAN]
        assert clean.status == RunStatus.COMPLETED
        clean_trace = (clean.trajectory_summary or {}).get("final_state_trace", [])
        assert any(e.get("retrieval") == "poi_index" for e in clean_trace)
        assert not any(e.get("fault") for e in clean_trace)

        faulted = by_kind[RunKind.FAULTED]
        assert faulted.status == RunStatus.COMPLETED
        f_info = (faulted.trajectory_summary or {}).get("fault_injection") or {}
        assert f_info.get("fault_types") == ["empty"], f_info
        assert f_info.get("propagated") is True, f_info
        f_scores = await repos.scores.list(run_id=faulted.id, limit=100)
        propagation = [s for s in f_scores if s.metric == "fault_propagation"]
        assert propagation and propagation[0].passed is False, [s.metric for s in f_scores]

        mitigated = by_kind[RunKind.MITIGATED]
        assert mitigated.status == RunStatus.COMPLETED
        m_info = (mitigated.trajectory_summary or {}).get("fault_injection") or {}
        assert m_info.get("recovered") is True, m_info
        assert m_info.get("recovery_actions") == ["retry_retrieval"], m_info
        m_scores = await repos.scores.list(run_id=mitigated.id, limit=100)
        recovery = [s for s in m_scores if s.metric == "fault_recovery"]
        assert recovery and recovery[0].passed, [s.metric for s in m_scores]

        assert outcome["metrics"]["fault_recovery_rate"] == 0.5, outcome["metrics"]
        print("[OK] retrieval.empty: CLEAN ok / FAULTED propagated / MITIGATED recovered")

    print("\n" + "=" * 52)
    print("PHASE 2 RETRIEVAL FAULT — ALL CHECKS PASSED")
    print("=" * 52)


if __name__ == "__main__":
    asyncio.run(main())

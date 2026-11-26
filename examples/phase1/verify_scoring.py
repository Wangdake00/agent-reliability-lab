"""Phase 1 — deterministic scoring end-to-end verification.

Creates a suite with two cases:
    * case-pass : expectations match real demo-agent behaviour
    * case-fail : expects a tool that is never called (must be scored FAILED)

Runs the experiment via the worker core, then asserts that scores were written
to Postgres and that the scorer actually discriminates pass from fail.

Run:  uv run python -m examples.phase1.verify_scoring
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


async def main() -> None:
    from apps.api.app.db.session import get_session_factory
    from agentlab.db.repositories import Repositories
    from agentlab.enums import AgentAdapterType, RunKind
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    factory = get_session_factory()

    async with factory() as sess:
        repos = Repositories(sess)

        agent = await repos.agents.create(
            name="phase1-scoring-agent", adapter_type=AgentAdapterType.LANGGRAPH
        )
        version = await repos.versions.create(
            agent_id=agent.id, version_tag="v1", graph_config={}
        )
        suite = await repos.suites.create(name="phase1-scoring-suite")

        # demo agent: planner → research(search_pois x2) → summarizer
        await repos.cases.create(
            suite_id=suite.id,
            title="case-pass",
            input={"query": "hangzhou"},
            expected={
                "final_status": "completed",
                "expected_tools": ["search_pois"],
                "min_steps": 3,
                "max_steps": 3,
            },
        )
        await repos.cases.create(
            suite_id=suite.id,
            title="case-fail",
            input={"query": "beijing"},
            expected={
                "final_status": "completed",
                "expected_tools": ["nonexistent_tool"],
                "forbidden_tools": ["search_pois"],
            },
        )

        exp = await repos.experiments.create(
            name="phase1-scoring-exp",
            agent_id=agent.id,
            agent_version_id=version.id,
            suite_id=suite.id,
            repeat_count=1,
            enable_mitigation=False,
        )
        await sess.commit()
        print(f"[1] experiment={exp.id}")

    print("[2] executing worker core (clean-only, no fault plan)...")
    outcome = await _execute_experiment_async(exp.id)
    print(f"[3] runs={outcome['total_runs']} errors={outcome['errors']} status={outcome['status']}")
    for r in outcome["results"]:
        overall = r["score"]["overall_status"]
        print(f"    run_kind={r['run_kind']:8s} overall={overall}")
        for s in r["score"]["scores"]:
            mark = "PASS" if s["passed"] else "FAIL"
            print(f"      [{mark}] {s['metric']:16s} {s['reason']}")

    # --- Assertions on persisted state (fresh session) ---
    async with factory() as check:
        crepos = Repositories(check)
        runs = await crepos.runs.list_by_experiment(exp.id)
        assert len(runs) == 2, f"expected 2 clean runs, got {len(runs)}"

        total_scores = 0
        per_case_status: dict[str, set[bool]] = {}
        for run in runs:
            assert RunKind(run.run_kind) == RunKind.CLEAN
            rows = await crepos.scores.list(run_id=run.id, limit=100)
            assert len(rows) == 5, f"run {run.id} expected 5 metrics, got {len(rows)}"
            total_scores += len(rows)

            case = await crepos.cases.get(run.case_id)
            assert all(r.judge == "deterministic" for r in rows)
            per_case_status.setdefault(case.title, set()).update(r.passed for r in rows)

        assert total_scores == 10, f"expected 10 score rows, got {total_scores}"
        print(f"[OK] persisted {total_scores} deterministic score rows")

        # case-pass → all 5 metrics passed
        assert per_case_status["case-pass"] == {True}, per_case_status["case-pass"]
        print("[OK] case-pass: all 5 metrics passed")

        # case-fail → has failing metrics (missing tool + forbidden tool + step band)
        assert False in per_case_status["case-fail"], per_case_status["case-fail"]
        assert True in per_case_status["case-fail"], "expected partial pass/fail mix"
        print("[OK] case-fail: scorer produced failing metrics")

        # Tool trajectory events actually captured
        sample = runs[0]
        events = await crepos.run_events.list(run_id=sample.id, limit=100)
        kinds = [e.event_type.value if hasattr(e.event_type, "value") else str(e.event_type) for e in events]
        tool_calls = [e for e in events if str(getattr(e.event_type, "value", e.event_type)) == "tool_call"]
        node_ends = [e for e in events if str(getattr(e.event_type, "value", e.event_type)) == "node_end"]
        assert len(tool_calls) == 2, f"expected 2 tool_call events, got {len(tool_calls)}"
        assert len(node_ends) == 3, f"expected 3 node_end events, got {len(node_ends)}"
        print(f"[OK] run_events captured: {len(tool_calls)} tool_call + {len(node_ends)} node_end "
              f"of {len(events)} total")

    print("\n" + "=" * 52)
    print("PHASE 1 DETERMINISTIC SCORING — ALL CHECKS PASSED")
    print("=" * 52)


if __name__ == "__main__":
    asyncio.run(main())

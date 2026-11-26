"""Phase 2 — MITIGATED recovery + repeated trials + version regression.

End-to-end verification against real Postgres, without Celery:

    1. A tool fault (``bad_fields`` on the 2nd ``search_pois`` call) is injected.
       * CLEAN runs pass.
       * FAULTED runs fail — the exception propagates.
       * MITIGATED runs retry and complete → recovery recorded.
    2. ``repeat_count=2`` produces two trials per run kind and the report
       aggregates them (Flaky Rate is computed per run kind).
    3. The baseline is captured, then compared against a candidate experiment
       without mitigation → the quality gate reports a regression.

Run:  uv run python -m examples.phase2.verify_recovery_regression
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
    from agentlab.scoring.reporting import build_regression_report, capture_baseline

    from apps.api.app.db.session import get_session_factory
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    factory = get_session_factory()

    # ------------------------------------------------------------------
    # 1. Fixtures — one agent, two versions, one case, one fault plan
    # ------------------------------------------------------------------
    async with factory() as sess:
        repos = Repositories(sess)
        agent = await repos.agents.create(
            name="phase2-recovery-agent", adapter_type=AgentAdapterType.LANGGRAPH
        )
        v1 = await repos.versions.create(agent_id=agent.id, version_tag="v1", graph_config={})
        v2 = await repos.versions.create(agent_id=agent.id, version_tag="v2", graph_config={})
        suite = await repos.suites.create(name="phase2-recovery-suite")
        case = await repos.cases.create(
            suite_id=suite.id,
            title="hangzhou-food",
            input={"query": "hangzhou"},
            expected={
                "final_status": "completed",
                "expected_tools": ["search_pois"],
                "min_steps": 3,
                "max_steps": 3,
            },
        )
        plan = await repos.fault_plans.create(
            name="phase2-bad-fields-plan",
            version=1,
            faults=[{
                "layer": "tool",
                "type": "bad_fields",
                "target": {"node": "research", "tool": "search_pois", "call_index": 1},
                "error_message": "search_pois returned malformed fields",
                "times": 1,
            }],
        )

        baseline_exp = await repos.experiments.create(
            name="phase2-baseline-mitigated",
            agent_id=agent.id,
            agent_version_id=v1.id,
            suite_id=suite.id,
            fault_plan_id=plan.id,
            repeat_count=2,
            enable_mitigation=True,
            timeout_seconds=30,
        )
        candidate_exp = await repos.experiments.create(
            name="phase2-candidate-no-mitigation",
            agent_id=agent.id,
            agent_version_id=v2.id,
            suite_id=suite.id,
            fault_plan_id=plan.id,
            repeat_count=1,
            enable_mitigation=False,
            timeout_seconds=30,
        )
        await sess.commit()
        print(f"[1] baseline experiment = {baseline_exp.id}")
        print(f"    candidate experiment = {candidate_exp.id}")

    # ------------------------------------------------------------------
    # 2. Execute the baseline (2 trials × 3 run kinds)
    # ------------------------------------------------------------------
    outcome = await _execute_experiment_async(baseline_exp.id)
    print(f"[2] baseline done: total={outcome['total_runs']} errors={outcome['errors']} "
          f"status={outcome['status']}")
    print(f"    metrics: pass_rate={outcome['metrics']['pass_rate']} "
          f"recovery_rate={outcome['metrics']['fault_recovery_rate']} "
          f"propagation_rate={outcome['metrics']['fault_propagation_rate']} "
          f"flaky_rate={outcome['metrics']['flaky_rate']}")

    # ------------------------------------------------------------------
    # 3. Assert run-level behaviour
    # ------------------------------------------------------------------
    async with factory() as sess:
        repos = Repositories(sess)
        runs = await repos.runs.list_by_experiment(baseline_exp.id)
        by_kind: dict[RunKind, list] = {}
        for r in runs:
            by_kind.setdefault(RunKind(r.run_kind), []).append(r)

        assert len(by_kind[RunKind.CLEAN]) == 2, by_kind
        assert len(by_kind[RunKind.FAULTED]) == 2, by_kind
        assert len(by_kind[RunKind.MITIGATED]) == 2, by_kind

        # CLEAN → completed
        for r in by_kind[RunKind.CLEAN]:
            assert RunStatus(r.status) == RunStatus.COMPLETED, r.status

        # FAULTED → failed + propagation recorded
        for r in by_kind[RunKind.FAULTED]:
            assert RunStatus(r.status) == RunStatus.FAILED, r.status
            info = (r.metadata or {}).get("fault_injection") or {}
            assert info.get("propagated") is True, info

        # MITIGATED → completed + recovery recorded
        for r in by_kind[RunKind.MITIGATED]:
            assert RunStatus(r.status) == RunStatus.COMPLETED, r.status
            summary = r.trajectory_summary or {}
            info = summary.get("fault_injection") or {}
            assert info.get("recovered") is True, summary
            assert info.get("recovery_actions"), summary

            scores = await repos.scores.list(run_id=r.id, limit=100)
            recovery = [s for s in scores if s.metric == "fault_recovery"]
            assert recovery and recovery[0].passed, [s.metric for s in scores]

            events = await repos.run_events.list(run_id=r.id, limit=100)
            fault_events = [
                e for e in events
                if str(getattr(e.event_type, "value", e.event_type)) == "fault_hit"
            ]
            assert fault_events, "MITIGATED run must record a fault_hit event"

        print("[OK] CLEAN completed / FAULTED failed+propagated / MITIGATED recovered")

        # Repeated trials aggregated; no flakiness with a deterministic agent
        assert outcome["metrics"]["fault_recovery_rate"] == 0.5, outcome["metrics"]
        assert outcome["metrics"]["fault_propagation_rate"] == 0.5, outcome["metrics"]
        assert outcome["flaky_cases"] == [], outcome["flaky_cases"]
        groups = {(p["case_id"], p["run_kind"]): p for p in outcome["per_case"]}
        assert groups[(case.id, "mitigated")]["trials_total"] == 2
        assert groups[(case.id, "mitigated")]["status"] == "passed"
        assert groups[(case.id, "faulted")]["status"] == "failed"
        print("[OK] 2 trials aggregated per run kind; Flaky Rate = 0.0")

    # ------------------------------------------------------------------
    # 4. Execute the candidate (no mitigation → should regress)
    # ------------------------------------------------------------------
    cand_outcome = await _execute_experiment_async(candidate_exp.id)
    print(f"[3] candidate done: total={cand_outcome['total_runs']} "
          f"errors={cand_outcome['errors']} "
          f"recovery_rate={cand_outcome['metrics']['fault_recovery_rate']}")

    # ------------------------------------------------------------------
    # 5. Baseline capture + regression report
    # ------------------------------------------------------------------
    async with factory() as sess:
        repos = Repositories(sess)
        baseline = await capture_baseline(repos, baseline_exp.id)
        await sess.commit()
        print(f"[4] baseline captured: {baseline.id}")

        report = await build_regression_report(
            repos,
            baseline_id=baseline.id,
            candidate_experiment_id=candidate_exp.id,
        )
        await sess.commit()

        overall = (
            report.overall_status.value
            if hasattr(report.overall_status, "value")
            else report.overall_status
        )
        print(f"[5] regression: status={overall} gate_passed={report.gate_passed}")
        for failure in report.gate_failures:
            print(f"      - {failure}")

        assert overall == "regressed", overall
        assert report.gate_passed is False
        assert report.gate_failures
        assert any(c["regression_status"] == "regressed" for c in report.per_case), report.per_case
        assert report.metrics_diff

    print("\n" + "=" * 58)
    print("PHASE 2 RECOVERY / REPEAT / REGRESSION — ALL CHECKS PASSED")
    print("=" * 58)


if __name__ == "__main__":
    asyncio.run(main())

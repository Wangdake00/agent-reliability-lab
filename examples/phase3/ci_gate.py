"""CI reliability gate — a deterministic healthy baseline/candidate pair.

This is the script invoked by ``.github/workflows/quality-gate.yml``.  It uses
real Postgres + the real worker core, compares baseline vs candidate through
``agentlab.scoring.reporting``, and exits non-zero when the quality gate
reports a regression.

Run:  uv run python -m examples.phase3.ci_gate
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

REPORT_PATH = _ROOT / "docs" / "ci-gate-report.html"


async def run_gate(suite_label: str, baseline_label: str, candidate_label: str) -> int:
    from agentlab.db.repositories import Repositories
    from agentlab.enums import AgentAdapterType
    from agentlab.scoring.reporting import (
        build_experiment_report,
        build_regression_report,
        capture_baseline,
    )

    from apps.api.app.db.session import get_session_factory
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async
    from examples.phase3.report import render_report

    factory = get_session_factory()
    async with factory() as sess:
        repos = Repositories(sess)
        agent = await repos.agents.create(
            name=f"ci-gate-agent-{suite_label}", adapter_type=AgentAdapterType.LANGGRAPH
        )
        baseline_version = await repos.versions.create(
            agent_id=agent.id, version_tag=baseline_label, graph_config={}
        )
        candidate_version = await repos.versions.create(
            agent_id=agent.id, version_tag=candidate_label, graph_config={}
        )
        suite = await repos.suites.create(name=suite_label, tags=["ci-gate"])
        await repos.cases.create(
            suite_id=suite.id,
            title="ci-gate-case",
            input={"query": "hangzhou"},
            expected={
                "expected_tools": ["search_pois"],
                "min_steps": 3,
                "max_steps": 3,
            },
        )
        plan = await repos.fault_plans.create(
            name="ci-gate-bad-fields",
            version=1,
            faults=[
                {
                    "layer": "tool",
                    "type": "bad_fields",
                    "target": {
                        "node": "research",
                        "tool": "search_pois",
                        "call_index": 0,
                    },
                    "times": 1,
                }
            ],
        )
        common = {
            "agent_id": agent.id,
            "suite_id": suite.id,
            "fault_plan_id": plan.id,
            "repeat_count": 1,
            "enable_mitigation": True,
            "timeout_seconds": 30,
            "quality_gate": {
                "allow_new_failure": False,
                "pass_rate_drop_max": 0.0,
                "recovery_rate_drop_max": 0.05,
                "propagation_rate_rise_max": 0.05,
                "flaky_rate_rise_max": 0.02,
                "p95_duration_increase_pct_max": None,
                "cost_increase_pct_max": None,
                # 场景内 FAULTED run 按设计失败，重放一致率不是健康判据
                "replay_consistency_min": None,
            },
        }
        baseline_exp = await repos.experiments.create(
            name=f"ci-baseline-{baseline_label}",
            agent_version_id=baseline_version.id,
            **common,
        )
        candidate_exp = await repos.experiments.create(
            name=f"ci-candidate-{candidate_label}",
            agent_version_id=candidate_version.id,
            **common,
        )
        await sess.commit()

    baseline_outcome = await _execute_experiment_async(baseline_exp.id)
    candidate_outcome = await _execute_experiment_async(candidate_exp.id)

    async with factory() as sess:
        repos = Repositories(sess)
        baseline = await capture_baseline(repos, baseline_exp.id)
        await sess.commit()
        regression = await build_regression_report(
            repos,
            baseline_id=baseline.id,
            candidate_experiment_id=candidate_exp.id,
        )
        await sess.commit()
        report = await build_experiment_report(repos, candidate_exp.id)

    overall = getattr(regression.overall_status, "value", regression.overall_status)
    gate_passed = bool(regression.gate_passed)

    print(f"[ci-gate] baseline  metrics={baseline_outcome['metrics']}")
    print(f"[ci-gate] candidate metrics={candidate_outcome['metrics']}")
    print(
        f"[ci-gate] overall={overall} gate_passed={gate_passed} "
        f"failures={regression.gate_failures}"
    )

    out = render_report(
        REPORT_PATH,
        title="AgentLab CI 可靠性门禁报告",
        metrics=report.metrics.to_dict(),
        per_case=report.per_case,
        runs=report.run_rows,
        gate={
            "overall_status": overall,
            "gate_passed": gate_passed,
            "gate_failures": regression.gate_failures,
        },
        notes=[
            f"suite={suite_label}",
            f"baseline={baseline_label}",
            f"candidate={candidate_label}",
            "两组均为 mitigated，用于验证门禁在健康变更上放行",
        ],
    )
    print(f"[ci-gate] report written: {out}")

    if not gate_passed:
        print("[ci-gate] FAIL — quality gate blocked the change")
        return 1
    print("[ci-gate] PASS")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentLab reliability CI gate")
    parser.add_argument("--suite", default="recipes-reliability")
    parser.add_argument("--baseline", default="baseline")
    parser.add_argument("--candidate", default="candidate")
    args = parser.parse_args()
    raise SystemExit(
        asyncio.run(run_gate(args.suite, args.baseline, args.candidate))
    )


if __name__ == "__main__":
    main()

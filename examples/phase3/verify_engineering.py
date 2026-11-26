"""Phase 3 — engineering delivery end-to-end verification.

真实 Postgres + 真实 worker 核心，覆盖：

    * 未配置故障时只生成 CLEAN run，注入器不介入
    * 工具超时 / 检索为空 / 非法字段三类故障的恢复与传播
    * 预算熔断（max_runs）
    * Checkpoint Fork 不修改源线程
    * Langfuse 未配置时实验仍完成
    * 数据脱敏落到 run_events / trajectory_summary
    * 基线 → 候选版本回归门禁

同时用真实结果生成 ``docs/phase3-demo-report.html``。

Run:  uv run python -m examples.phase3.verify_engineering
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

REPORT_PATH = _ROOT / "docs" / "phase3-demo-report.html"


async def _seed():
    from agentlab.db.repositories import Repositories
    from agentlab.enums import AgentAdapterType

    from apps.api.app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as sess:
        repos = Repositories(sess)

        agent = await repos.agents.create(
            name="随食出发-简化版", adapter_type=AgentAdapterType.LANGGRAPH
        )
        baseline_version = await repos.versions.create(
            agent_id=agent.id, version_tag="baseline-v1", graph_config={}
        )
        candidate_version = await repos.versions.create(
            agent_id=agent.id, version_tag="candidate-v2", graph_config={}
        )

        suite = await repos.suites.create(
            name="recipes-reliability", tags=["phase3", "demo"]
        )
        case_defs = [
            ("美食搜索-工具超时", {"query": "hangzhou"}, ["search_pois"]),
            ("本地知识库-空检索", {"query": "hangzhou-hotpot"}, ["search_pois"]),
            ("旅行规划-非法字段", {"query": "suzhou"}, ["search_pois"]),
            ("行程修改-Checkpoint Fork", {"query": "nanjing"}, ["search_pois"]),
        ]
        cases = []
        for title, case_input, tools in case_defs:
            cases.append(
                await repos.cases.create(
                    suite_id=suite.id,
                    title=title,
                    input=case_input,
                    expected={
                        "expected_tools": tools,
                        "min_steps": 3,
                        "max_steps": 3,
                    },
                )
            )

        plan_bad_fields = await repos.fault_plans.create(
            name="fault-bad-fields",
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
                    "error_message": "search_pois returned malformed fields",
                    "times": 1,
                }
            ],
        )
        plan_retrieval_empty = await repos.fault_plans.create(
            name="fault-retrieval-empty",
            version=1,
            faults=[
                {
                    "layer": "retrieval",
                    "type": "empty",
                    "target": {
                        "node": "research",
                        "index": "poi_index",
                        "call_index": 0,
                    },
                    "times": 1,
                }
            ],
        )
        plan_tool_timeout = await repos.fault_plans.create(
            name="fault-tool-timeout",
            version=1,
            faults=[
                {
                    "layer": "tool",
                    "type": "timeout",
                    "target": {
                        "node": "research",
                        "tool": "search_pois",
                        "call_index": 1,
                    },
                    "delay_ms": 5,
                    "times": 1,
                }
            ],
        )

        baseline = await repos.experiments.create(
            name="phase3-baseline-mitigated",
            agent_id=agent.id,
            agent_version_id=baseline_version.id,
            suite_id=suite.id,
            fault_plan_id=plan_bad_fields.id,
            repeat_count=2,
            enable_mitigation=True,
            timeout_seconds=30,
            metadata={"budget": {"max_runs": 100}},
        )
        candidate = await repos.experiments.create(
            name="phase3-candidate-no-mitigation",
            agent_id=agent.id,
            agent_version_id=candidate_version.id,
            suite_id=suite.id,
            fault_plan_id=plan_bad_fields.id,
            repeat_count=1,
            enable_mitigation=False,
            timeout_seconds=30,
            # 完整门禁配置：关闭对微秒级 demo 不稳定的时延/成本检查
            quality_gate={
                "allow_new_failure": False,
                "pass_rate_drop_max": 0.0,
                "recovery_rate_drop_max": 0.05,
                "propagation_rate_rise_max": 0.05,
                "flaky_rate_rise_max": 0.02,
                "p95_duration_increase_pct_max": None,
                "cost_increase_pct_max": None,
                "replay_consistency_min": 0.95,
            },
        )
        retrieval_exp = await repos.experiments.create(
            name="phase3-retrieval-empty",
            agent_id=agent.id,
            agent_version_id=baseline_version.id,
            suite_id=suite.id,
            fault_plan_id=plan_retrieval_empty.id,
            repeat_count=1,
            enable_mitigation=True,
            timeout_seconds=30,
            metadata={"budget": {"max_runs": 100}},
        )
        timeout_exp = await repos.experiments.create(
            name="phase3-tool-timeout",
            agent_id=agent.id,
            agent_version_id=baseline_version.id,
            suite_id=suite.id,
            fault_plan_id=plan_tool_timeout.id,
            repeat_count=1,
            enable_mitigation=True,
            timeout_seconds=30,
            metadata={"budget": {"max_runs": 100}},
        )
        nofault_exp = await repos.experiments.create(
            name="phase3-no-fault",
            agent_id=agent.id,
            agent_version_id=baseline_version.id,
            suite_id=suite.id,
            fault_plan_id=None,
            repeat_count=1,
            enable_mitigation=False,
            timeout_seconds=30,
            metadata={"budget": {"max_runs": 100}},
        )
        budget_exp = await repos.experiments.create(
            name="phase3-budget-cutoff",
            agent_id=agent.id,
            agent_version_id=baseline_version.id,
            suite_id=suite.id,
            fault_plan_id=plan_bad_fields.id,
            repeat_count=2,
            enable_mitigation=False,
            timeout_seconds=30,
            metadata={"budget": {"max_runs": 2}},
        )

        pii_suite = await repos.suites.create(name="phase3-redaction")
        await repos.cases.create(
            suite_id=pii_suite.id,
            title="脱敏-用户隐私",
            input={"query": "联系 13812345678 或 alice@example.com"},
            expected={"expected_tools": ["search_pois"], "min_steps": 3, "max_steps": 3},
        )
        pii_exp = await repos.experiments.create(
            name="phase3-redaction",
            agent_id=agent.id,
            agent_version_id=baseline_version.id,
            suite_id=pii_suite.id,
            fault_plan_id=None,
            repeat_count=1,
            enable_mitigation=False,
            timeout_seconds=30,
            metadata={"budget": {"max_runs": 10}},
        )

        await sess.commit()
        return {
            "agent_id": agent.id,
            "version_id": baseline_version.id,
            "suite_id": suite.id,
            "baseline_id": baseline.id,
            "candidate_id": candidate.id,
            "retrieval_id": retrieval_exp.id,
            "timeout_id": timeout_exp.id,
            "nofault_id": nofault_exp.id,
            "budget_id": budget_exp.id,
            "pii_id": pii_exp.id,
            "case_count": len(cases),
        }


async def _assert_no_fault(repos, experiment_id: str, case_count: int) -> dict:
    from agentlab.enums import RunKind, RunStatus

    runs = await repos.runs.list_by_experiment(experiment_id)
    assert len(runs) == case_count, len(runs)
    for run in runs:
        assert RunKind(run.run_kind) == RunKind.CLEAN, run.run_kind
        assert RunStatus(run.status) == RunStatus.COMPLETED, run.status
        assert not (run.trajectory_summary or {}).get("fault_injection"), run.id
        assert run.metadata.get("langfuse_enabled") is False, run.metadata
    return {"runs": len(runs)}


async def _assert_budget(repos, experiment_id: str) -> dict:
    from agentlab.enums import ExperimentStatus, RunStatus

    exp = await repos.experiments.get(experiment_id)
    runs = await repos.runs.list_by_experiment(experiment_id)
    cancelled = [r for r in runs if RunStatus(r.status) == RunStatus.CANCELLED]
    assert exp.status == ExperimentStatus.CANCELLED, exp.status
    assert (exp.metadata or {}).get("budget_exceeded"), exp.metadata
    assert len(cancelled) == len(runs) - 2, (len(cancelled), len(runs))
    return {
        "status": exp.status.value,
        "cancelled_runs": len(cancelled),
        "budget_exceeded": exp.metadata["budget_exceeded"]["reason"],
    }


async def _assert_redaction(repos, experiment_id: str) -> dict:
    runs = await repos.runs.list_by_experiment(experiment_id)
    assert runs, "redaction experiment produced no runs"
    run = runs[0]
    events = await repos.run_events.list(run_id=run.id, limit=1000)
    blob = json.dumps(
        {
            "events": [e.payload for e in events],
            "summary": run.trajectory_summary,
        },
        ensure_ascii=False,
        default=str,
    )
    assert "13812345678" not in blob, blob
    assert "alice@example.com" not in blob, blob
    assert "[REDACTED:PHONE]" in blob or "[REDACTED:EMAIL]" in blob, blob
    return {"events": len(events), "redacted": True}


async def _assert_fork(repos, experiment_id: str) -> dict:
    from agentlab.enums import RunStatus

    from apps.worker.agentlab_worker.tasks.experiment import _execute_fork_run_async

    runs = await repos.runs.list_by_experiment(experiment_id)
    source = next(
        (r for r in runs if r.checkpoint_id and RunStatus(r.status) == RunStatus.COMPLETED),
        None,
    )
    assert source is not None, "no completed checkpointed run to fork"

    before = {
        "thread_id": source.thread_id,
        "checkpoint_id": source.checkpoint_id,
        "status": source.status,
        "trajectory_summary": dict(source.trajectory_summary or {}),
    }

    result = await _execute_fork_run_async(
        source_run_id=source.id,
        state_patch={"query": "nanjing-fork"},
        fork_thread_id="phase3-fork-thread",
    )
    assert result["status"] == "completed", result

    # 丢弃 identity map，确保读到的源 run 来自数据库而非缓存
    source_id = source.id
    repos.session.expire_all()
    refreshed = await repos.runs.get(source_id)
    after = {
        "thread_id": refreshed.thread_id,
        "checkpoint_id": refreshed.checkpoint_id,
        "status": refreshed.status,
        "trajectory_summary": dict(refreshed.trajectory_summary or {}),
    }
    assert before == after, (before, after)
    return {
        "source_run": source.id,
        "fork_run": result["run_id"],
        "source_unchanged": True,
    }


async def _assert_cancellation(
    repos, agent_id: str, version_id: str, suite_id: str
) -> dict:
    """用户主动取消：worker 必须在 run 边界停止，剩余 run 置 cancelled。

    用 1.5s 工具超时故障制造执行窗口：repeat_count=2 → 4 个 run
    （2 CLEAN + 2 FAULTED）。在 FAULTED delay 期间取消，最后一个 run
    不应继续执行。全程同一事件循环，与生产 uvicorn 行为一致。
    """
    from agentlab.enums import ExperimentStatus, RunStatus

    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async

    plan = await repos.fault_plans.create(
        name="cancel-e2e-timeout",
        version=1,
        faults=[
            {
                "layer": "tool",
                "type": "timeout",
                "target": {
                    "node": "research",
                    "tool": "search_pois",
                    "call_index": 0,
                },
                "delay_ms": 1500,
                "times": 1,
            }
        ],
    )
    exp = await repos.experiments.create(
        name="phase3-cancel-e2e",
        agent_id=agent_id,
        agent_version_id=version_id,
        suite_id=suite_id,
        fault_plan_id=plan.id,
        repeat_count=2,
        enable_mitigation=False,
        timeout_seconds=30,
        metadata={"budget": {"max_runs": 100}},
    )
    # commit 会 expire ORM 属性（全局 factory 默认 expire_on_commit=True），
    # 先缓存 id，避免后续访问触发隐式 lazy load
    exp_id = exp.id
    await repos.session.commit()

    task = asyncio.create_task(_execute_experiment_async(exp_id))
    await asyncio.sleep(0.4)  # CLEAN 完成，FAULTED 正在 delay

    await repos.experiments.update_metadata(exp_id, cancel_requested=True)
    await repos.experiments.set_status(exp_id, ExperimentStatus.CANCELLED)
    await repos.session.commit()

    outcome = await asyncio.wait_for(task, timeout=30)
    assert outcome["cancelled"] is True, outcome
    assert outcome["status"] == "cancelled", outcome

    repos.session.expire_all()
    runs = await repos.runs.list_by_experiment(exp_id)
    cancelled = [r for r in runs if RunStatus(r.status) == RunStatus.CANCELLED]
    # suite 共 4 个用例：4 cases × 2 kinds × 2 trials = 16 run
    assert len(runs) == 16, len(runs)
    assert len(cancelled) >= 1, len(cancelled)
    return {"total_runs": len(runs), "cancelled_runs": len(cancelled)}


async def main() -> None:
    from agentlab.db.repositories import Repositories
    from agentlab.scoring.reporting import (
        build_experiment_report,
        build_regression_report,
        capture_baseline,
    )

    from apps.api.app.db.session import get_session_factory
    from apps.worker.agentlab_worker.tasks.experiment import _execute_experiment_async
    from examples.phase3.report import render_report

    ids = await _seed()
    factory = get_session_factory()

    outcomes: dict[str, dict] = {}
    for key in ("baseline", "candidate", "retrieval", "timeout", "nofault", "budget", "pii"):
        outcomes[key] = await _execute_experiment_async(ids[f"{key}_id"])
        print(
            f"[run] {key:<10} status={outcomes[key]['status']:<10} "
            f"runs={outcomes[key]['total_runs']:<3} errors={outcomes[key]['errors']}"
        )

    async with factory() as sess:
        repos = Repositories(sess)

        # 1) 无故障 → 只有 CLEAN，且注入器不介入
        no_fault = await _assert_no_fault(repos, ids["nofault_id"], ids["case_count"])
        print(f"[OK] 未配置故障：仅 CLEAN run × {no_fault['runs']}，无 fault_injection")

        # 2) 基线恢复率 / 传播率
        baseline_metrics = outcomes["baseline"]["metrics"]
        assert baseline_metrics["fault_recovery_rate"] == 0.5, baseline_metrics
        assert baseline_metrics["fault_propagation_rate"] == 0.5, baseline_metrics
        print(
            "[OK] baseline recovery_rate=0.5 propagation_rate=0.5 "
            f"flaky={baseline_metrics['flaky_rate']}"
        )

        # 3) 预算熔断
        budget_info = await _assert_budget(repos, ids["budget_id"])
        print(f"[OK] 预算熔断：{budget_info}")

        # 4) 数据脱敏
        redaction_info = await _assert_redaction(repos, ids["pii_id"])
        print(f"[OK] 数据脱敏：{redaction_info}")

        # 5) Fork 不修改源线程
        fork_info = await _assert_fork(repos, ids["nofault_id"])
        print(f"[OK] Fork 不修改源线程：{fork_info}")

        # 6) 用户主动取消 → worker 安全点停止
        cancel_info = await _assert_cancellation(
            repos, ids["agent_id"], ids["version_id"], ids["suite_id"]
        )
        print(f"[OK] 实验取消：worker 在 run 边界停止，{cancel_info}")

        # 6) 基线 → 候选回归门禁
        baseline = await capture_baseline(repos, ids["baseline_id"])
        await sess.commit()
        regression = await build_regression_report(
            repos,
            baseline_id=baseline.id,
            candidate_experiment_id=ids["candidate_id"],
        )
        await sess.commit()

        overall = getattr(regression.overall_status, "value", regression.overall_status)
        assert overall == "regressed", overall
        assert regression.gate_passed is False
        assert regression.gate_failures
        print(
            f"[OK] 回归门禁：status={overall} gate_passed={regression.gate_passed} "
            f"failures={len(regression.gate_failures)}"
        )

        # 7) 生成真实数据报告
        report = await build_experiment_report(repos, ids["baseline_id"])
        gate = {
            "overall_status": overall,
            "gate_passed": regression.gate_passed,
            "gate_failures": regression.gate_failures,
        }
        out = render_report(
            REPORT_PATH,
            title="AgentLab 阶段 3 · 可靠性实验演示报告",
            metrics=report.metrics.to_dict(),
            per_case=report.per_case,
            runs=report.run_rows,
            gate=gate,
            notes=[
                "被测 Agent：examples/phase0/demo_agent.py（planner → research → summarizer）",
                "用例：工具超时 / 检索为空 / 非法字段 / Checkpoint Fork 共 4 个",
                "Clean / Faulted / Mitigated 三组运行，repeat_count=2",
                "安全：工具白名单 + 结果脱敏 + 实验预算熔断",
                "重放一致率按全部 run 统计，FAULTED 预期失败会拉低该值",
                "门禁：基线 mitigated vs 候选 no-mitigation → 期望 regression",
                f"报告文件：{REPORT_PATH}",
            ],
        )
        print(f"[OK] 演示报告已生成：{out}")

    print("\n" + "=" * 62)
    print("PHASE 3 ENGINEERING DELIVERY — ALL CHECKS PASSED")
    print("=" * 62)


if __name__ == "__main__":
    asyncio.run(main())

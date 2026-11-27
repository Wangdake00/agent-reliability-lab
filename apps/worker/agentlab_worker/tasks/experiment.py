"""Celery tasks — experiment lifecycle (Phase 1 real execution).

Flow:
    run_experiment (sync, wraps asyncio.run)
        └─ asyncio.run(_execute_experiment_async)
              └─ loads Experiment + Suite + Cases + FaultPlan via Repositories
              └─ expands → Run rows (dedup_key 幂等)
              └─ CLEAN first → warms RecordingStore
              └─ FAULTED/MITIGATED next → ReplayPolicy cache→fault→live
              └─ updates Run statuses + Experiment COMPLETED/FAILED

Task entry-points are **sync** — Celery's default executor doesn't run async
functions directly.  Every heavy async path is wrapped in ``asyncio.run(...)``.
"""

from __future__ import annotations

import asyncio
import traceback
from typing import Any

from celery import shared_task
import structlog

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_recording_store() -> Any:
    """Create the shared response store used by every worker entry-point."""
    from agentlab.config import get_settings
    from agentlab.recording.response_store import RedisRecordingStore

    settings = get_settings()
    return RedisRecordingStore(
        settings.redis_url,
        ttl_seconds=settings.recording_ttl_seconds,
    )


def _orm_to_model(model_cls: Any, orm: Any) -> Any:
    """Build a domain model from an ORM row.

    Only keys declared on the domain model are passed — domain models use
    ``extra="forbid"``, so ORM-only columns (e.g. ``created_at`` on RunEvent)
    must be filtered out.
    """
    allowed = set(model_cls.model_fields)
    raw = {k: v for k, v in orm.__dict__.items() if not k.startswith("_")}
    return model_cls(**{k: v for k, v in raw.items() if k in allowed})


def _extract_fault_points(fault_spec: dict[str, Any] | None) -> list[tuple[str | None, str, str, int]]:
    """Convert FaultSpec JSON → list of (node, target_kind, target_name, call_index).

    FaultSpec shape (domain.py):
        {"version": 1,
         "faults": [{"layer": "tool", "type": "tool_timeout",
                     "target": {"node": "research", "tool": "search_pois",
                                "call_index": 1},
                     ...}]}
    """
    if not fault_spec:
        return []
    out: list[tuple[str | None, str, str, int]] = []
    for f in fault_spec.get("faults", []):
        layer = f.get("layer", "tool")
        target = f.get("target", {})
        node = target.get("node")
        if layer == "tool":
            target_kind = "tool"
            target_name = target.get("tool", "")
        elif layer == "model":
            target_kind = "model"
            target_name = target.get("model", "")
        elif layer == "retrieval":
            target_kind = "retrieval"
            target_name = target.get("index", "")
        else:
            continue
        call_index = target.get("call_index", 0) or 0
        out.append((node, target_kind, target_name, call_index))
    return out


def _build_tool_policy(experiment_metadata: dict[str, Any] | None) -> Any | None:
    """Build the experiment-level tool policy (allowlist + write-tool deny).

    ``metadata.enforce_tool_policy = False`` can opt out for local debugging;
    otherwise the platform-level defaults from :class:`Settings` apply.
    """
    from agentlab.config import get_settings
    from agentlab.security.tool_policy import ToolPolicy

    meta = experiment_metadata or {}
    if meta.get("enforce_tool_policy") is False:
        return None

    settings = get_settings()
    return ToolPolicy.from_config(
        meta.get("tool_allowlist") or settings.tool_allowlist,
        meta.get("tool_denylist") or settings.tool_denylist,
    )


def _redaction_enabled() -> bool:
    from agentlab.config import get_settings

    return bool(get_settings().redaction_enabled)


# ---------------------------------------------------------------------------
# Event capture + scoring
# ---------------------------------------------------------------------------


async def _emit_trace_events(repositories: Any, run_id: str, final_state: dict[str, Any]) -> None:
    """Persist node_end / tool_call events from the graph's trace.

    The deterministic scorer reads tool names and node counts back out of
    ``run_events``, so the trace has to be materialized as events — otherwise
    trajectory checks always see an empty event list.
    """
    from agentlab.security.redaction import redact_data

    trace = (final_state or {}).get("trace", []) or []
    redact = _redaction_enabled()

    # Node sequence (collapse consecutive repeats) → step-count check
    nodes: list[str] = []
    for entry in trace:
        node = entry.get("node")
        if node and (not nodes or nodes[-1] != node):
            nodes.append(node)
    for node in nodes:
        await repositories.run_events.log(run_id, "node_end", node_name=node)

    # Tool calls → trajectory match check
    for entry in trace:
        tool = entry.get("tool")
        if not tool:
            continue
        await repositories.run_events.log(
            run_id,
            "tool_call",
            node_name=entry.get("node"),
            tool_name=tool,
            call_index=entry.get("call_index"),
            payload={"args": redact_data(entry.get("args", {}), enabled=redact)},
        )

    # 检索调用也记录为工具调用，方便回放/审计
    for entry in trace:
        index = entry.get("retrieval")
        if not index:
            continue
        await repositories.run_events.log(
            run_id,
            "tool_call",
            node_name=entry.get("node"),
            tool_name=str(index),
            call_index=entry.get("call_index"),
            payload={
                "kind": "retrieval",
                "args": redact_data({"query": entry.get("query")}, enabled=redact),
            },
        )

    # Fault hits / recovery actions → auditable fault trail
    for entry in trace:
        fault = entry.get("fault")
        if not fault:
            continue
        await repositories.run_events.log(
            run_id,
            "fault_hit",
            node_name=entry.get("node"),
            tool_name=entry.get("tool"),
            call_index=entry.get("call_index"),
            fault_id=fault.get("id"),
            payload=redact_data(
                {
                    **fault,
                    "recovered": bool(entry.get("recovered")),
                    "recovery_action": entry.get("recovery_action"),
                    "attempts": entry.get("attempts", 1),
                },
                enabled=redact,
            ),
        )


def _summarize_faults(final_state: dict[str, Any]) -> dict[str, Any] | None:
    """Derive fault-injection / recovery facts from the graph trace.

    Returns ``None`` when the run was never faulted (CLEAN runs or a fault
    plan that missed).  The shape feeds both the ``runs.trajectory_summary``
    JSON and the deterministic scorer's recovery check.
    """
    trace = (final_state or {}).get("trace", []) or []
    faults = [
        e["fault"] for e in trace
        if isinstance(e, dict) and e.get("fault")
    ]
    if not faults:
        return None

    actions = [
        e.get("recovery_action") for e in trace
        if isinstance(e, dict) and e.get("recovery_action")
    ]
    # 会污染下游结果的故障类型（空结果 / 错误字段 / 检索错误）
    degraded_types = {
        "empty_result", "bad_fields", "http_error",
        "empty", "wrong", "duplicate", "stale",
    }
    has_degraded = any(f.get("type") in degraded_types for f in faults)
    # 有降级故障但没有恢复动作 → 错误结论 / 错误调用，视为传播
    propagated = has_degraded and not actions
    return {
        "faults_injected": len(faults),
        "fault_ids": sorted({f.get("id") for f in faults if f.get("id")}),
        "fault_types": sorted({f.get("type") for f in faults if f.get("type")}),
        "recovered": not propagated,
        "propagated": propagated,
        "recovery_actions": actions,
    }


async def _score_and_persist(
    *, repositories: Any, run_orm: Any, case_orm: Any
) -> dict[str, Any]:
    """Run the deterministic scorer over one finished run and store every score."""
    from agentlab.models.domain import Run as DomainRun
    from agentlab.models.domain import RunEvent as DomainRunEvent
    from agentlab.models.domain import TestCase as DomainTestCase
    from agentlab.scoring.deterministic import DeterministicScorer

    run_domain = _orm_to_model(DomainRun, run_orm)
    case_domain = _orm_to_model(DomainTestCase, case_orm)
    event_orms = await repositories.run_events.list(run_id=run_orm.id, limit=1000)
    events = [_orm_to_model(DomainRunEvent, e) for e in event_orms]

    result = DeterministicScorer().score(run_domain, case_domain, events)

    for s in result.scores:
        await repositories.scores.create(
            run_id=s.run_id,
            case_id=s.case_id,
            metric=s.metric,
            score=s.score,
            passed=s.passed,
            reason=s.reason,
            judge=s.judge,
            details=s.details,
        )

    return {
        "overall_status": result.overall_status.value,
        "scores": [
            {"metric": s.metric, "passed": s.passed, "reason": s.reason}
            for s in result.scores
        ],
    }


# ---------------------------------------------------------------------------
# Per-run async core
# ---------------------------------------------------------------------------


async def _execute_one_run(
    *,
    repositories: Any,
    run_orm: Any,
    case_orm: Any,
    agent_version_orm: Any,
    fault_plan_orm: Any | None,
    recording_store: Any,
    experiment_id: str,
    tool_policy: Any | None = None,
) -> dict[str, Any]:
    from agentlab.enums import RunKind, RunStatus
    from agentlab.models.domain import FaultPlan as DomainFaultPlan
    from agentlab.models.domain import TestCase as DomainTestCase
    from agentlab.observability import get_tracer
    from agentlab.recording.replay_policy import ReplayPolicy
    from agentlab_adapters.langgraph import LangGraphAdapter

    from apps.worker.agentlab_worker.executor import (
        _parse_graph_config,
        get_or_build_graph,
        get_runtime_spec,
        spawn_runner,
    )

    domain_case = _orm_to_model(DomainTestCase, case_orm)
    run_kind = RunKind(run_orm.run_kind)

    # -----------------------------------------------------------------
    # 路线 V: subprocess spawn（graph_config.runtime 存在时走这里）
    # -----------------------------------------------------------------
    runtime = get_runtime_spec(agent_version_orm.id, agent_version_orm.graph_config)
    _, _, factory_kwargs, factory_path, _ = _parse_graph_config(
        agent_version_orm.id, agent_version_orm.graph_config
    )

    await repositories.runs.set_status(run_orm.id, RunStatus.RUNNING)

    if runtime is not None:
        # FAULTED / MITIGATED 需要一份序列化的故障计划；CLEAN 不需要。
        plan_json: dict[str, Any] | None = None
        if run_kind in (RunKind.FAULTED, RunKind.MITIGATED):
            if fault_plan_orm is None:
                raise RuntimeError(
                    f"run_kind={run_kind.value} 需要关联故障计划（fault_plan_id），"
                    "请在创建实验时选择 FaultPlan，或改用 CLEAN"
                )
            plan_json = {
                "version": fault_plan_orm.version,
                "faults": fault_plan_orm.faults,
            }

        case_input = (
            domain_case.input
            if isinstance(domain_case.input, dict)
            else {"query": str(domain_case.input)}
        )
        # Langfuse 关联也给 spawn run 挂上（可选项）
        tracer = get_tracer()
        run_trace = tracer.start_run_trace(
            run_id=run_orm.id,
            run_kind=run_kind.value,
            case_id=case_orm.id,
            experiment_id=experiment_id,
        )
        await repositories.runs.update_metadata(
            run_orm.id,
            langfuse_trace_id=run_orm.id,
            langfuse_enabled=run_trace is not None,
        )

        try:
            result = spawn_runner(
                runtime=runtime,
                factory_path=factory_path,
                kwargs=factory_kwargs,
                case_input=case_input,
                run_kind=run_kind.value.upper(),
                run_id=run_orm.id,
                agent_version_id=agent_version_orm.id,
                fault_plan=plan_json,
            )
        except Exception as exc:
            # 故障运行失败 → 记录为故障传播（对齐 import 模式语义）
            if run_kind != RunKind.CLEAN and plan_json is not None:
                await repositories.runs.update_metadata(
                    run_orm.id,
                    fault_injection={
                        "faults_injected": None,
                        "recovered": False,
                        "propagated": True,
                        "error": str(exc)[:2000],
                    },
                )
                await repositories.run_events.log(
                    run_orm.id,
                    "exception",
                    payload={"stage": "spawn_runner", "error": str(exc)[:2000]},
                )
            raise

        # 成功的故障运行：把 runner 回传的注入/恢复摘要挂到 run 元数据
        if result.get("fault_summary"):
            await repositories.runs.update_metadata(
                run_orm.id,
                fault_injection=result["fault_summary"],
            )
            for event in result.get("trajectory", []):
                if isinstance(event, dict) and event.get("event_type") in (
                    "fault_hit", "fault_error", "recovery_retry",
                ):
                    await repositories.run_events.log(
                        run_orm.id,
                        event["event_type"],
                        payload=event,
                    )
    else:
        # --- 路线 I: import 模式（原有逻辑不变） ---
        graph = get_or_build_graph(agent_version_orm.id, agent_version_orm.graph_config)

        # Langfuse 关联（可选项；未配置时 no-op，不影响实验）
        tracer = get_tracer()
        run_trace = tracer.start_run_trace(
            run_id=run_orm.id,
            run_kind=run_kind.value,
            case_id=case_orm.id,
            experiment_id=experiment_id,
        )
        await repositories.runs.update_metadata(
            run_orm.id,
            langfuse_trace_id=run_orm.id,
            langfuse_enabled=run_trace is not None,
        )

        # ORM stores `version` + `faults` separately; domain.FaultPlan needs both as Pydantic
        domain_plan: DomainFaultPlan | None = None
        if fault_plan_orm is not None:
            domain_plan = DomainFaultPlan(
                name=fault_plan_orm.name or "runtime-fault-plan",
                version=fault_plan_orm.version,
                faults=fault_plan_orm.faults,
            )
            plan_dict = {"version": fault_plan_orm.version, "faults": fault_plan_orm.faults}
        else:
            plan_dict = None
        fault_points = _extract_fault_points(plan_dict)

        adapter = LangGraphAdapter(graph)

        context: dict[str, Any] = {
            "experiment_id": experiment_id,
            "case_id": case_orm.id,
            "agent_id": agent_version_orm.agent_id,
            "agent_version_id": agent_version_orm.id,
            "run_kind": run_kind.value,
        }
        if tool_policy is not None:
            context["tool_policy"] = tool_policy

        if run_kind == RunKind.CLEAN:
            # CLEAN: live execution + record every tool call
            context["recording"] = recording_store
        elif run_kind in (RunKind.FAULTED, RunKind.MITIGATED):
            # FAULTED / MITIGATED:  LangGraphFaultHook needs domain.FaultPlan
            if domain_plan:
                context["fault_plan"] = domain_plan
            if fault_points:
                context["policy"] = ReplayPolicy(
                    store=recording_store,
                    experiment_id=experiment_id,
                    fault_points=fault_points,
                )
            # MITIGATED 开启真实恢复策略（重试 / 降级），FAULTED 保持故障传播
            context["recovery"] = run_kind == RunKind.MITIGATED

        try:
            result = await adapter.run(domain_case, context=context)
        except Exception as e:
            # 故障运行失败 → 记录为故障传播，供恢复率 / 传播率统计
            if run_kind != RunKind.CLEAN and domain_plan is not None:
                await repositories.runs.update_metadata(
                    run_orm.id,
                    fault_injection={
                        "faults_injected": None,
                        "recovered": False,
                        "propagated": True,
                        "error": str(e),
                    },
                )
                await repositories.run_events.log(
                    run_orm.id,
                    "exception",
                    payload={"stage": "adapter.run", "error": str(e)},
                )
            raise

    from agentlab.security.redaction import redact_data

    trajectory = result.get("trajectory", [])
    final_state = result.get("final_state", {}) or {}
    trajectory_summary: dict[str, Any] = {
        "num_checkpoints": len(trajectory),
        "final_state_trace": redact_data(
            list(final_state.get("trace", [])), enabled=_redaction_enabled()
        ),
        # 供断言规则的 state_equals / state_contains 读取
        "final_state": redact_data(final_state, enabled=_redaction_enabled()),
    }
    fault_summary = _summarize_faults(final_state)
    if fault_summary is not None:
        trajectory_summary["fault_injection"] = fault_summary

    # 1. Materialize the trace as events (feeds the scoring checks)
    await _emit_trace_events(repositories, run_orm.id, final_state)

    # 2. Close the run
    await repositories.runs.update_on_complete(
        run_orm.id,
        thread_id=result.get("thread_id"),
        checkpoint_id=result.get("checkpoint_id"),
        trajectory_summary=trajectory_summary,
        input_tokens=0,
        output_tokens=0,
        total_cost_usd=0.0,
    )

    await repositories.run_events.log(
        run_orm.id,
        "checkpoint",
        payload={"run_kind": run_kind.value, "num_checkpoints": len(trajectory)},
    )

    # 3. Score the finished run
    score_summary = await _score_and_persist(
        repositories=repositories, run_orm=run_orm, case_orm=case_orm
    )

    # 4. Best-effort trace score association
    tracer.record_scores(run_trace, score_summary["scores"], trace_id=run_orm.id)
    tracer.flush()

    return {
        "run_id": run_orm.id,
        "run_kind": run_kind.value,
        "status": "completed",
        "checkpoints": len(trajectory),
        "score": score_summary,
    }


# ---------------------------------------------------------------------------
# Checkpoint fork (Phase 2)
# ---------------------------------------------------------------------------


async def _execute_fork_run_async(
    *,
    source_run_id: str,
    checkpoint_id: str | None = None,
    state_patch: dict[str, Any] | None = None,
    fork_thread_id: str | None = None,
) -> dict[str, Any]:
    """Branch a new run off an existing run's checkpoint.

    The source thread is never mutated (verified in phase 0).  The forked run
    is persisted as a sibling run of the source experiment so its scores and
    metrics roll up with the rest of the experiment.
    """
    from uuid import uuid4

    from agentlab.db.repositories import Repositories
    from agentlab.enums import RunKind, RunStatus
    from agentlab.models.domain import FaultPlan as DomainFaultPlan
    from agentlab_adapters.langgraph import LangGraphAdapter

    from apps.api.app.db.session import get_session_factory
    from apps.worker.agentlab_worker.executor import get_or_build_graph

    factory = get_session_factory()
    async with factory() as sess:
        repos = Repositories(sess)

        source = await repos.runs.get(source_run_id)
        if source is None:
            raise ValueError(f"source run {source_run_id} not found")
        case = await repos.cases.get(source.case_id)
        if case is None:
            raise ValueError(f"case {source.case_id} not found")
        exp = await repos.experiments.get(source.experiment_id)
        version = await repos.versions.get(source.agent_version_id)
        if version is None:
            raise ValueError(f"AgentVersion {source.agent_version_id} not found")

        cp = checkpoint_id or source.checkpoint_id
        if not cp:
            raise ValueError("source run has no checkpoint_id to fork from")

        run_kind = RunKind(source.run_kind)
        fork_run = await repos.runs.create_run(
            experiment_id=source.experiment_id,
            case_id=source.case_id,
            run_kind=run_kind,
            trial_no=(source.trial_no or 0) + 1,
            agent_id=source.agent_id,
            agent_version_id=source.agent_version_id,
            dedup_key=f"fork_{source.id}_{uuid4().hex[:8]}",
            metadata={
                "forked_from_run_id": source.id,
                "fork_checkpoint_id": cp,
                "state_patch": state_patch or {},
            },
        )
        await sess.commit()
        await repos.runs.set_status(fork_run.id, RunStatus.RUNNING)
        await sess.commit()

        fault_plan_orm = None
        if exp is not None and exp.fault_plan_id:
            fault_plan_orm = await repos.fault_plans.get(exp.fault_plan_id)
        domain_plan = None
        if fault_plan_orm is not None:
            domain_plan = DomainFaultPlan(
                name=fault_plan_orm.name or "fork-fault-plan",
                version=fault_plan_orm.version,
                faults=fault_plan_orm.faults,
            )

        context: dict[str, Any] = {
            "experiment_id": source.experiment_id,
            "case_id": source.case_id,
            "agent_id": source.agent_id,
            "agent_version_id": source.agent_version_id,
            "run_kind": run_kind.value,
            "fork_thread_id": fork_thread_id or f"fork-{uuid4().hex[:8]}",
            "recovery": run_kind == RunKind.MITIGATED,
        }
        if domain_plan is not None:
            context["fault_plan"] = domain_plan
        tool_policy = _build_tool_policy(exp.metadata if exp is not None else None)
        if tool_policy is not None:
            context["tool_policy"] = tool_policy

        try:
            graph = get_or_build_graph(version.id, version.graph_config)
            adapter = LangGraphAdapter(graph)
            result = await adapter.fork(cp, state_patch or {}, context=context)
        except Exception as e:
            await repos.runs.update_metadata(
                fork_run.id,
                fault_injection={"recovered": False, "propagated": True, "error": str(e)},
            )
            await repos.runs.set_status(fork_run.id, RunStatus.FAILED, error_message=str(e))
            await sess.commit()
            raise

        from agentlab.security.redaction import redact_data

        final_state = result.get("final_state", {}) or {}
        trajectory = await adapter.get_trajectory(result["run_id"])
        summary: dict[str, Any] = {
            "num_checkpoints": len(trajectory),
            "final_state_trace": redact_data(
                list(final_state.get("trace", [])), enabled=_redaction_enabled()
            ),
            "final_state": redact_data(final_state, enabled=_redaction_enabled()),
            "fork": {
                "source_run_id": source.id,
                "source_checkpoint_id": cp,
                "state_patch": state_patch or {},
            },
        }
        fault_summary = _summarize_faults(final_state)
        if fault_summary is not None:
            summary["fault_injection"] = fault_summary

        await _emit_trace_events(repos, fork_run.id, final_state)
        await repos.runs.update_on_complete(
            fork_run.id,
            thread_id=result.get("thread_id"),
            checkpoint_id=cp,
            trajectory_summary=summary,
        )
        await repos.run_events.log(
            fork_run.id,
            "checkpoint",
            payload={"forked_from_run_id": source.id, "checkpoint_id": cp},
        )
        score = await _score_and_persist(
            repositories=repos, run_orm=fork_run, case_orm=case
        )
        await sess.commit()

        return {
            "run_id": fork_run.id,
            "source_run_id": source.id,
            "thread_id": result.get("thread_id"),
            "checkpoint_id": cp,
            "status": "completed",
            "score": score,
        }


# ---------------------------------------------------------------------------
# Async experiment orchestration
# ---------------------------------------------------------------------------


async def _execute_experiment_async(experiment_id: str) -> dict[str, Any]:
    from apps.api.app.db.session import get_session_factory
    from agentlab.config import get_settings
    from agentlab.db.repositories import Repositories
    from agentlab.enums import ExperimentStatus, RunKind, RunStatus
    from agentlab.security.budget import Budget, BudgetTracker

    factory = get_session_factory()

    async with factory() as sess:
        repos = Repositories(sess)

        # --- 1. Load experiment deps ---
        exp = await repos.experiments.get(experiment_id)
        if exp is None:
            raise ValueError(f"Experiment {experiment_id} not found")

        version = await repos.versions.get(exp.agent_version_id)
        if version is None:
            raise ValueError(f"AgentVersion {exp.agent_version_id} not found")

        suite = await repos.suites.get(exp.suite_id)
        if suite is None:
            raise ValueError(f"TestSuite {exp.suite_id} not found")

        cases = await repos.cases.list_for_suite(suite.id)
        if not cases:
            raise ValueError(f"TestSuite {suite.id} has zero cases")

        fault_plan = None
        if exp.fault_plan_id:
            fault_plan = await repos.fault_plans.get(exp.fault_plan_id)

        # --- 2. Expand → Run rows (dedup_key makes this idempotent) ---
        run_kinds: list[RunKind] = [RunKind.CLEAN, RunKind.FAULTED]
        if exp.enable_mitigation:
            run_kinds.append(RunKind.MITIGATED)
        if fault_plan is None:
            run_kinds = [RunKind.CLEAN]

        persisted_runs: list[Any] = []
        for case in cases:
            for run_kind in run_kinds:
                for trial in range(exp.repeat_count):
                    dedup = f"{exp.id}_{case.id}_{run_kind.value}_{trial}"
                    r = await repos.runs.create_run(
                        experiment_id=exp.id,
                        case_id=case.id,
                        run_kind=run_kind,
                        trial_no=trial,
                        agent_id=exp.agent_id,
                        agent_version_id=exp.agent_version_id,
                        dedup_key=dedup,
                    )
                    persisted_runs.append(r)

        # --- 3. Mark RUNNING + flush so rows are visible ---
        await repos.experiments.set_status(exp.id, ExperimentStatus.RUNNING)
        recording_store = _create_recording_store()
        # A retry must warm a fresh cache instead of mixing partial recordings.
        recording_store.clear(exp.id)
        await sess.commit()

        # --- 4. Execute (CLEAN first → warms recording for FAULTED/MITIGATED) ---
        def _kind_order(r: Any) -> int:
            return {"clean": 0, "faulted": 1, "mitigated": 2}[RunKind(r.run_kind).value]

        persisted_runs.sort(key=_kind_order)

        # 实验级预算：metadata.budget 优先，否则使用全局默认值
        budget = Budget.from_settings(get_settings(), exp.metadata)
        tracker = BudgetTracker(budget)
        tool_policy = _build_tool_policy(exp.metadata)
        budget_exceeded: dict[str, Any] | None = None

        results: list[dict[str, Any]] = []
        error_count = 0
        cancel_requested = False

        for index, run_orm in enumerate(persisted_runs):
            # 安全点：每个 run 开始前重新读取实验状态，响应用户取消。
            # 必须 refresh —— API 在另一个会话里写入 cancel_requested。
            await sess.refresh(exp)
            if (exp.metadata or {}).get("cancel_requested") or exp.status == ExperimentStatus.CANCELLED:
                cancel_requested = True
                for remaining in persisted_runs[index:]:
                    await repos.runs.set_status(
                        remaining.id,
                        RunStatus.CANCELLED,
                        error_message="cancelled by user",
                    )
                await sess.commit()
                break

            decision = tracker.can_start()
            if not decision.allowed:
                # 预算耗尽：剩余 run 不再执行，统一置为 cancelled
                budget_exceeded = {
                    "reason": decision.reason,
                    "exceeded": decision.exceeded,
                    "usage": tracker.snapshot(),
                    "remaining_runs": len(persisted_runs) - index,
                }
                for remaining in persisted_runs[index:]:
                    await repos.runs.set_status(
                        remaining.id,
                        RunStatus.CANCELLED,
                        error_message=decision.reason,
                    )
                await sess.commit()
                break

            tracker.mark_started()
            case = next(c for c in cases if c.id == run_orm.case_id)
            try:
                res = await _execute_one_run(
                    repositories=repos,
                    run_orm=run_orm,
                    case_orm=case,
                    agent_version_orm=version,
                    fault_plan_orm=fault_plan,
                    recording_store=recording_store,
                    experiment_id=exp.id,
                    tool_policy=tool_policy,
                )
                results.append(res)
                await sess.commit()
            except Exception as e:
                log.error("run.execution_failed", run_id=run_orm.id, err=str(e))
                await repos.runs.set_status(
                    run_orm.id, RunStatus.FAILED, error_message=str(e)
                )
                await sess.commit()
                error_count += 1

            # 成功/失败都计入预算消耗，避免失败重试绕过上限
            tracker.record(
                duration_ms=run_orm.duration_ms,
                cost_usd=run_orm.total_cost_usd,
                input_tokens=run_orm.input_tokens,
                output_tokens=run_orm.output_tokens,
            )

        # --- 5. Finalize experiment ---
        if cancel_requested:
            final_status = ExperimentStatus.CANCELLED
        elif budget_exceeded is not None:
            final_status = ExperimentStatus.CANCELLED
            await repos.experiments.update_metadata(
                exp.id,
                budget_exceeded=budget_exceeded,
                budget_usage=tracker.snapshot(),
            )
        elif error_count == len(persisted_runs):
            final_status = ExperimentStatus.FAILED
        else:
            final_status = ExperimentStatus.COMPLETED
        await repos.experiments.set_status(exp.id, final_status)
        await sess.commit()

        status_breakdown = await repos.runs.aggregate_status(exp.id)

        # --- 6. Aggregate metrics (pass rate / recovery / flaky) ---
        from agentlab.scoring.reporting import build_experiment_report

        report = await build_experiment_report(repos, exp.id)

        return {
            "experiment_id": exp.id,
            "status": final_status.value,
            "total_runs": len(persisted_runs),
            "errors": error_count,
            "status_breakdown": status_breakdown,
            "budget": tracker.snapshot(),
            "budget_exceeded": budget_exceeded,
            "cancelled": cancel_requested,
            "metrics": report.metrics.to_dict(),
            "flaky_cases": report.flaky_cases,
            "per_case": report.per_case,
            "results": results,
        }


# ---------------------------------------------------------------------------
# Celery task entry-points (sync wrappers)
# ---------------------------------------------------------------------------


@shared_task(name="agentlab.run_experiment", bind=True, task_track_started=True)
def run_experiment(self, experiment_id: str) -> dict[str, Any]:
    """Expand + execute every run for an experiment, persist results."""
    log.info("run_experiment.started", experiment_id=experiment_id, task_id=self.request.id)
    try:
        outcome = asyncio.run(_execute_experiment_async(experiment_id))
        log.info("run_experiment.done", experiment_id=experiment_id, **outcome)
        return outcome
    except Exception as e:
        log.error(
            "run_experiment.failed", experiment_id=experiment_id,
            err=str(e), traceback=traceback.format_exc(),
        )
        raise self.retry(exc=e, countdown=10, max_retries=3)


@shared_task(name="agentlab.run_run", bind=True)
def run_run(self, run_id: str) -> dict[str, Any]:
    """Execute a single run standalone (kept for future fan-out patterns)."""
    from apps.api.app.db.session import get_session_factory
    from agentlab.db.repositories import Repositories
    from agentlab.enums import RunKind, RunStatus

    async def _go() -> dict[str, Any]:
        factory = get_session_factory()
        async with factory() as sess:
            repos = Repositories(sess)
            run = await repos.runs.get(run_id)
            if run is None:
                return {"run_id": run_id, "status": "missing"}
            case = await repos.cases.get(run.case_id)
            version = await repos.versions.get(run.agent_version_id)
            fault_plan = None
            if RunKind(run.run_kind) in (RunKind.FAULTED, RunKind.MITIGATED):
                exp = await repos.experiments.get(run.experiment_id)
                if exp and exp.fault_plan_id:
                    fault_plan = await repos.fault_plans.get(exp.fault_plan_id)
            store = _create_recording_store()
            try:
                return await _execute_one_run(
                    repositories=repos, run_orm=run, case_orm=case,
                    agent_version_orm=version, fault_plan_orm=fault_plan,
                    recording_store=store, experiment_id=run.experiment_id,
                )
            except Exception as e:
                await repos.runs.set_status(
                    run.id, RunStatus.FAILED, error_message=str(e)
                )
                await sess.commit()
                raise

    log.info("run_run.started", run_id=run_id, task_id=self.request.id)
    return asyncio.run(_go())


@shared_task(name="agentlab.score_run", bind=True)
def score_run(self, run_id: str) -> dict[str, Any]:
    """Re-run deterministic scoring on an already finished run."""
    from apps.api.app.db.session import get_session_factory
    from agentlab.db.repositories import Repositories

    async def _go() -> dict[str, Any]:
        factory = get_session_factory()
        async with factory() as sess:
            repos = Repositories(sess)
            run = await repos.runs.get(run_id)
            if run is None:
                return {"run_id": run_id, "status": "missing"}
            case = await repos.cases.get(run.case_id)
            summary = await _score_and_persist(
                repositories=repos, run_orm=run, case_orm=case
            )
            await sess.commit()
            return {"run_id": run_id, **summary}

    log.info("score_run.started", run_id=run_id, task_id=self.request.id)
    return asyncio.run(_go())


@shared_task(name="agentlab.fork_run", bind=True)
def fork_run(
    self,
    source_run_id: str,
    checkpoint_id: str | None = None,
    state_patch: dict[str, Any] | None = None,
    fork_thread_id: str | None = None,
) -> dict[str, Any]:
    """Fork a new run off ``source_run_id``'s checkpoint (Phase 2)."""
    log.info("fork_run.started", source_run_id=source_run_id, task_id=self.request.id)
    return asyncio.run(
        _execute_fork_run_async(
            source_run_id=source_run_id,
            checkpoint_id=checkpoint_id,
            state_patch=state_patch,
            fork_thread_id=fork_thread_id,
        )
    )


@shared_task(name="agentlab.finalize_experiment", bind=True)
def finalize_experiment(self, experiment_id: str) -> dict[str, Any]:
    """Aggregate run statuses — Phase 1 placeholder."""
    log.info("finalize_experiment.started", experiment_id=experiment_id)

    async def _go() -> dict[str, Any]:
        from apps.api.app.db.session import get_session_factory
        from agentlab.db.repositories import Repositories
        factory = get_session_factory()
        async with factory() as sess:
            repos = Repositories(sess)
            breakdown = await repos.runs.aggregate_status(experiment_id)
            return {"experiment_id": experiment_id, "breakdown": breakdown}

    return asyncio.run(_go())

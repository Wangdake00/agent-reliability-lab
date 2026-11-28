# -*- coding: utf-8 -*-
"""Standalone single-machine engine tests (no real LLM / no target venv)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


MATRIX = {
    "$schema": "agentlab-experiment-matrix-v1",
    "target": {
        "name": "demo",
        "factory": "demo:build_graph",
        "venv_python": "python",
        "cwd": ".",
        "env_file": "",
        "timeout_seconds": 60,
    },
    "trials": 1,
    "cases": [
        {"id": "c1", "group": "main", "query": "问题一",
         "assertions": [{"type": "answer_contains", "value": "ok"}]},
        {"id": "c2", "group": "other", "query": "问题二"},
    ],
    "fault_plans": {
        "F1": {"faults": [{"id": "f", "layer": "model", "type": "rate_limit",
                            "target": {}, "times": 1}]},
    },
    "blocks": [{"id": "A", "fault_plan": "F1", "case_groups": ["main", "other"]}],
}


def test_expand_jobs_counts_kinds() -> None:
    from agentlab_cli.standalone import expand_jobs

    jobs = expand_jobs(MATRIX)
    assert len(jobs) == 2 * 3  # 2 cases × 3 kinds
    kinds = {j["kind"] for j in jobs}
    assert kinds == {"CLEAN", "FAULTED", "MITIGATED"}
    assert all(j["plan"]["faults"] for j in jobs if j["kind"] != "CLEAN")
    assert all(j["plan"] is not None for j in jobs)


def test_expand_jobs_rejects_empty_group() -> None:
    from agentlab_cli.standalone import expand_jobs

    bad = {**MATRIX, "blocks": [{"id": "X", "fault_plan": "F1", "case_groups": ["nope"]}]}
    with pytest.raises(ValueError, match="no case in groups"):
        expand_jobs(bad)


def test_build_case_input_default_template() -> None:
    from agentlab_cli.standalone import _build_case_input

    built = _build_case_input({"messages": [{"role": "user", "content": "{query}"}]},
                              {"query": "宫保鸡丁"})
    assert built == {"messages": [{"role": "user", "content": "宫保鸡丁"}]}


def test_judge_score_answer_with_fake_client() -> None:
    from agentlab.scoring.llm_judge import LLMJudge

    judge = LLMJudge(client=lambda p: '```json\n{"score": 4, "reason": "基本可用"}\n```')
    r = judge.score_answer(query="q", answer="a")
    assert r is not None and r.score == 4.0 and r.passed
    assert r.reason == "基本可用"


def test_judge_dedrades_on_bad_output() -> None:
    from agentlab.scoring.llm_judge import LLMJudge

    judge = LLMJudge(client=lambda p: "完全不是 JSON 的输出")
    assert judge.score_answer(query="q", answer="a") is None
    assert judge.last_error and "no score" in judge.last_error


def test_judge_from_env_missing_key_is_none() -> None:
    from agentlab.scoring.llm_judge import LLMJudge

    assert LLMJudge.from_env({}) is None


def test_assertions_answer_contains_and_state() -> None:
    from agentlab_cli.standalone import RunRecord, evaluate_assertions

    job = {"case": {"id": "c1", "assertions": [
        {"type": "answer_contains", "value": "OK"},
        {"type": "answer_not_contains", "value": "崩溃"},
        {"type": "state_contains", "path": "answer", "value": "OK"},
        {"type": "answer_contains", "value": "不存在的词"},
    ]}, "kind": "CLEAN"}
    rec = RunRecord(
        run_id="r", block="A", fault_plan="F1", case_id="c1", case_group="main",
        query="q", run_kind="CLEAN", trial=1, ts="", success=True, duration_ms=100,
        answer="一切 OK，正常返回",
    )
    results = evaluate_assertions(MATRIX, job, rec)
    assert [r["passed"] for r in results] == [True, True, True, False]


def test_aggregate_metrics_shapes() -> None:
    from agentlab_cli.standalone import RunRecord, aggregate

    def rec(rid, kind, success, dur, injected=0, recovered=None, judge=None, hit=False):
        return RunRecord(
            run_id=rid, block="A", fault_plan="F1", case_id="c1", case_group="main",
            query="q", run_kind=kind, trial=1, ts="", success=success, duration_ms=dur,
            fault_summary={"faults_injected": injected, "recovered": recovered},
            fault_events=[{"event_type": "fault_hit"}] if hit else [],
            judge_score=judge,
        )

    records = [
        rec("1", "CLEAN", True, 1000, judge=5.0),
        rec("2", "FAULTED", True, 1500, injected=1, judge=5.0, hit=True),
        rec("3", "MITIGATED", True, 2000, injected=1, recovered=True, judge=5.0, hit=True),
    ]
    s = aggregate(MATRIX, records)
    assert s["total_runs"] == 3 and s["failed_runs"] == 0
    assert s["injection_hit_rate"] == 1.0
    assert s["clean_success_rate"] == 1.0
    assert s["faulted_propagation_rate"] == 0.0
    assert s["faulted_graceful_rate"] == 1.0
    assert s["mitigated_recovery_rate"] == 1.0
    assert s["recovery_latency_overhead_ms"]["mean"] == 1000
    assert s["degradation_quality_gap"]["mean"] == 0.0


def test_init_target_scans_demo_project(tmp_path: Path) -> None:
    from agentlab_cli.standalone import init_target

    proj = tmp_path / "myagent"
    (proj / "app" / "agents").mkdir(parents=True)
    (proj / ".venv" / "Scripts").mkdir(parents=True)
    (proj / ".venv" / "Scripts" / "python.exe").write_text("", encoding="utf-8")
    (proj / ".env").write_text("DASHSCOPE_API_KEY=sk-x\n", encoding="utf-8")
    (proj / "app" / "agents" / "graph.py").write_text(
        "from langgraph.graph import StateGraph\n"
        "def _build_graph():\n    return StateGraph(dict)\n",
        encoding="utf-8",
    )

    out = init_target(proj, tmp_path / "gen.json")
    cfg = json.loads(out.read_text(encoding="utf-8"))
    assert cfg["target"]["factory"] == "app.agents.graph:_build_graph"
    assert cfg["target"]["venv_python"].endswith("python.exe")
    assert cfg["target"]["env_file"].endswith(".env")


def test_render_report_is_self_contained(tmp_path: Path) -> None:
    from agentlab_cli.report_html import write_report
    from agentlab_cli.standalone import RunRecord, aggregate

    rec = RunRecord(
        run_id="r1", block="A", fault_plan="F1", case_id="c1", case_group="main",
        query="q", run_kind="FAULTED", trial=1, ts="", success=True, duration_ms=900,
        answer="😢 对话处理失败", fault_summary={"faults_injected": 1, "recovered": False},
        judge_score=1.0,
    )
    summary = aggregate(MATRIX, [rec])
    html_text = write_report(MATRIX, [rec.to_dict()], summary, tmp_path / "r.html")
    content = html_text.read_text(encoding="utf-8")
    assert content.startswith("<!DOCTYPE html>")
    assert "优雅降级失效" in content  # auto-finding caught the defect
    assert "<script src" not in content  # no external deps

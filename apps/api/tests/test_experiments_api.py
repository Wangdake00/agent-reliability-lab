"""API integration tests — experiment CRUD, progress snapshot and SSE."""

from __future__ import annotations

import asyncio

import pytest
from agentlab.enums import ExperimentStatus, RunKind, RunStatus


@pytest.mark.asyncio
async def test_health(client) -> None:
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_create_and_list_experiment_with_budget(client, seeded) -> None:
    payload = {
        "name": "api-created-exp",
        "agent_id": seeded["agent"].id,
        "agent_version_id": seeded["version"].id,
        "suite_id": seeded["suite"].id,
        "repeat_count": 2,
        "enable_mitigation": True,
        "budget": {"max_runs": 10, "max_cost_usd": 1.5},
        "tool_allowlist": ["search_pois", "lookup_documents"],
    }
    resp = await client.post("/api/v1/experiments", json=payload)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["code"] == 0
    created = body["data"]
    assert created["name"] == "api-created-exp"
    assert created["metadata"]["budget"]["max_runs"] == 10
    assert created["metadata"]["tool_allowlist"] == ["search_pois", "lookup_documents"]

    listing = await client.get("/api/v1/experiments")
    assert listing.status_code == 200
    ids = [item["id"] for item in listing.json()["data"]]
    assert created["id"] in ids


@pytest.mark.asyncio
async def test_progress_snapshot(client, repos, seeded) -> None:
    exp = seeded["experiment"]
    common = {
        "experiment_id": exp.id,
        "case_id": seeded["case"].id,
        "agent_id": seeded["agent"].id,
        "agent_version_id": seeded["version"].id,
    }
    clean = await repos.runs.create_run(**common, run_kind=RunKind.CLEAN, trial_no=0)
    faulted = await repos.runs.create_run(**common, run_kind=RunKind.FAULTED, trial_no=0)
    await repos.runs.set_status(clean.id, RunStatus.COMPLETED)
    await repos.runs.set_status(faulted.id, RunStatus.FAILED, error_message="boom")
    await repos.experiments.set_status(exp.id, ExperimentStatus.RUNNING)
    await repos.session.commit()

    resp = await client.get(f"/api/v1/experiments/{exp.id}/progress")
    assert resp.status_code == 200, resp.text
    snap = resp.json()["data"]
    assert snap["experiment_id"] == exp.id
    assert snap["status"] == "running"
    assert snap["terminal"] is False
    assert snap["total_runs"] == 2
    assert snap["finished_runs"] == 2
    assert snap["percent"] == 100.0
    assert snap["status_counts"]["completed"] == 1
    assert snap["status_counts"]["failed"] == 1
    assert {r["run_kind"] for r in snap["runs"]} == {"clean", "faulted"}


@pytest.mark.asyncio
async def test_progress_stream_returns_sse_frames(client, repos, seeded) -> None:
    exp = seeded["experiment"]
    await repos.experiments.set_status(exp.id, ExperimentStatus.COMPLETED)
    await repos.session.commit()

    lines: list[str] = []
    async with client.stream(
        "GET", f"/api/v1/experiments/{exp.id}/progress/stream"
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        async for line in resp.aiter_lines():
            lines.append(line)
            if line == "" and any(item.startswith("event: done") for item in lines):
                break

    assert any(item == "event: progress" for item in lines), lines
    assert any(item == "event: done" for item in lines), lines


@pytest.mark.asyncio
async def test_background_submit_returns_queued(client, monkeypatch, seeded) -> None:
    exp = seeded["experiment"]
    started = asyncio.Event()

    async def _fake_execute(experiment_id: str) -> dict:
        started.set()
        await asyncio.sleep(0)
        return {"experiment_id": experiment_id, "status": "completed"}

    import apps.worker.agentlab_worker.tasks.experiment as worker_module

    monkeypatch.setattr(worker_module, "_execute_experiment_async", _fake_execute)

    resp = await client.post(
        f"/api/v1/experiments/{exp.id}/submit?background=true"
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "queued"
    assert data["background"] is True
    assert data["progress_url"].endswith("/progress/stream")

    detail = await client.get(f"/api/v1/experiments/{exp.id}")
    assert detail.json()["data"]["status"] == "queued"


@pytest.mark.asyncio
async def test_fault_plans_route_not_captured_by_id(client) -> None:
    """回归测试：/experiments/fault-plans 不能被 /{experiment_id} 捕获。"""
    resp = await client.get("/api/v1/experiments/fault-plans")
    assert resp.status_code == 200, resp.text
    assert isinstance(resp.json()["data"], list)


@pytest.mark.asyncio
async def test_cancel_draft_experiment(client, repos, seeded) -> None:
    exp = seeded["experiment"]
    resp = await client.post(f"/api/v1/experiments/{exp.id}/cancel")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "cancelled"

    detail = await client.get(f"/api/v1/experiments/{exp.id}")
    body = detail.json()["data"]
    assert body["status"] == "cancelled"
    assert body["metadata"]["cancel_requested"] is True


@pytest.mark.asyncio
async def test_cancel_terminal_experiment_rejected(client, repos, seeded) -> None:
    exp = seeded["experiment"]
    await repos.experiments.set_status(exp.id, ExperimentStatus.COMPLETED)
    await repos.session.commit()

    resp = await client.post(f"/api/v1/experiments/{exp.id}/cancel")
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_create_case_persists_assertions(client, seeded) -> None:
    """用例的 assertions 规则需要原样落库并在列表接口回读。"""
    assertions = [
        {"type": "tool_called", "tool": "search_pois", "min_calls": 1},
        {"type": "state_equals", "path": "summary", "value": "杭州"},
    ]
    resp = await client.post(
        f"/api/v1/suites/{seeded['suite'].id}/cases",
        json={
            "title": "assertion-case",
            "input": {"query": "hangzhou"},
            "expected": {"assertions": assertions},
        },
    )
    assert resp.status_code == 200, resp.text
    created = resp.json()["data"]
    assert created["expected"]["assertions"] == assertions

    listing = await client.get(f"/api/v1/suites/{seeded['suite'].id}/cases")
    assert listing.status_code == 200
    items = listing.json()["data"]
    match = next(item for item in items if item["id"] == created["id"])
    assert match["expected"]["assertions"] == assertions


# 注：worker 安全点取消的重型 E2E 在 examples/phase3/verify_engineering.py
# 中验证（单事件循环）。ASGITransport 下后台任务会复用跨 loop 的全局
# engine，不适合在 pytest 里做真实后台执行。

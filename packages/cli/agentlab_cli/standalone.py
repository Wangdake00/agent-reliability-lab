"""Standalone single-machine experiment engine — no database, no broker.

This is the "one command" path::

    agentlab run  examples/experiments/suishichufa_matrix.json
    agentlab init C:/path/to/target_agent

It drives the target agent's venv through ``agentlab_runner.client``
(spawn mode), scores runs with deterministic assertions + an optional LLM
judge, aggregates the reliability metrics, and writes a self-contained
HTML report.  Results are recorded in a resumable JSONL file — rerunning
the same config skips already-completed runs.

Matrix config schema (JSON or YAML)::

    {
      "target": {
        "factory": "app.agents.graph:_build_graph",
        "venv_python": ".../.venv/Scripts/python.exe",
        "cwd": "...", "env_file": "...", "timeout_seconds": 240
      },
      "trials": 1,
      "cases":   [{"id": ..., "group": ..., "query": ..., "assertions": [...]}],
      "fault_plans": {"F1": {"faults": [...]}},
      "blocks":  [{"id": "A", "fault_plan": "F1", "case_groups": [...]}],
      "judge":   {"model": "qwen-flash"}          # optional
    }

Run kinds are always CLEAN / FAULTED / MITIGATED (fault plans apply to the
latter two).
"""

from __future__ import annotations

import json
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RUN_KINDS = ("CLEAN", "FAULTED", "MITIGATED")
FAULT_EVENTS = {"fault_hit", "fault_error", "recovery_retry"}
INPUT_ERROR_TYPES = {"InputValidationError"}


@dataclass
class RunRecord:
    """One executed run — also the JSONL serialization shape."""

    run_id: str
    block: str
    fault_plan: str
    case_id: str
    case_group: str
    query: str
    run_kind: str
    trial: int
    ts: str
    success: bool
    duration_ms: int
    answer: str = ""
    error_type: str = ""
    error: str = ""
    fault_summary: dict[str, Any] | None = None
    fault_events: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    judge_score: float | None = None
    judge_reason: str = ""
    judge_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

def load_config(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix in (".yaml", ".yml"):
        import yaml
        return yaml.safe_load(text)
    return json.loads(text)


def load_env_file(path: str | None) -> dict[str, str]:
    """Parse a ``.env`` file into a dict (missing file → empty)."""
    if not path or not Path(path).exists():
        return {}
    env: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------

def expand_jobs(matrix: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand blocks × cases × run kinds × trials into a flat job list."""
    trials = int(matrix.get("trials", 1))
    jobs: list[dict[str, Any]] = []
    for block in matrix["blocks"]:
        plan_name = block["fault_plan"]
        plan = matrix["fault_plans"][plan_name]
        cases = [c for c in matrix["cases"] if c["group"] in block["case_groups"]]
        if not cases:
            raise ValueError(f"block {block['id']}: no case in groups {block['case_groups']}")
        for case in cases:
            for kind in RUN_KINDS:
                for trial in range(1, trials + 1):
                    jobs.append({
                        "block": block["id"], "plan_name": plan_name, "plan": plan,
                        "case": case, "kind": kind, "trial": trial,
                    })
    return jobs


def execute_matrix(
    matrix: dict[str, Any],
    *,
    results_dir: str | Path,
    fresh: bool = False,
    judge: Any | None = None,
    log: Any = print,
) -> dict[str, Any]:
    """Run (or resume) the matrix, then judge + aggregate.

    Returns the summary dict; artifacts are written under ``results_dir``.

    Two target modes:
    - spawn (default): target is a LangGraph venv, driven via
      ``agentlab_runner.client.run_in_target_venv``.
    - ``target.mode == "http"``: target is a running HTTP server; an
      LLM fault proxy sits between it and its provider (language-agnostic).
    """
    from agentlab_runner.client import RuntimeSpec, RunnerSpawnError, run_in_target_venv
    from agentlab_cli.http_mode import DEFAULT_PROXY_PORT

    tgt = matrix["target"]
    is_http = tgt.get("mode") == "http"
    if is_http:
        from agentlab_cli.http_mode import LLMFaultProxy
        proxy = LLMFaultProxy(
            upstream=tgt["llm_upstream"],
            port=int(tgt.get("proxy_port", DEFAULT_PROXY_PORT)),
        )
        proxy.start()
        log(f"[proxy] LLM fault proxy on 127.0.0.1:{proxy.port} -> {proxy.upstream}")
    else:
        proxy = None
        runtime = RuntimeSpec(
            venv_python=tgt["venv_python"],
            cwd=tgt.get("cwd", ""),
            env_file=tgt.get("env_file", ""),
            timeout=int(tgt.get("timeout_seconds", 300)),
        )
        factory = tgt["factory"]
        input_builder = tgt.get("input") or {"messages": [{"role": "user", "content": "{query}"}]}

    rd = Path(results_dir)
    rd.mkdir(parents=True, exist_ok=True)
    jsonl = rd / "matrix_runs.jsonl"

    done: set[str] = set()
    records: list[RunRecord] = []
    if jsonl.exists() and not fresh:
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("phase") == "run" and rec.get("success"):
                # Only *successful* runs count as done — failed runs retry
                # on resume (e.g. after fixing a config bug mid-matrix).
                done.add(f"{rec['block']}|{rec['case_id']}|{rec['run_kind']}|{rec['trial']}")

    jobs = expand_jobs(matrix)
    log(f"[run] {len(jobs)} runs planned, {len(done)} already done (resumable)")

    abort: str | None = None
    for i, job in enumerate(jobs, 1):
        case, kind = job["case"], job["kind"]
        key = f"{job['block']}|{case['id']}|{kind}|{job['trial']}"
        if key in done:
            log(f"[run {i}/{len(jobs)}] SKIP {key}")
            continue

        run_id = f"mx-{job['block'].lower()}-{case['id']}-{kind.lower()}-t{job['trial']}-{uuid.uuid4().hex[:6]}"
        t0 = time.monotonic()
        rec = RunRecord(
            run_id=run_id, block=job["block"], fault_plan=job["plan_name"],
            case_id=case["id"], case_group=case["group"], query=case["query"],
            run_kind=kind, trial=job["trial"], ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
            success=False, duration_ms=0,
        )
        try:
            if proxy is not None:
                from agentlab_cli.http_mode import call_http_target, fault_summary_from_events
                proxy.reset()
                proxy.set_plan(job["plan"] if kind != "CLEAN" else None)
                case_input = dict(case["input"]) if isinstance(case.get("input"), dict) \
                    else {"query": case["query"]}
                hr = call_http_target(tgt, case_input)
                proxy.set_plan(None)  # passthrough between runs — never mis-fire
                # Record the audit trail *before* failing: an injected fault
                # that made the run fail is exactly when we need it.
                evs = proxy.pop_events()
                rec.fault_summary = fault_summary_from_events(evs, kind, hr.success)
                # Normalize to the spawn-mode event contract so aggregate()
                # and the HTML report treat both paths uniformly.
                rec.fault_events = [
                    {"event_type": "fault_hit" if e.get("injected") else "passthrough",
                     "model": e.get("model"), "fault_type": e.get("fault_type"),
                     "detail": e.get("detail")}
                    for e in evs
                ]
                if not hr.success:
                    raise RuntimeError(hr.error)
                rec.success = True
                rec.answer = hr.answer
            else:
                blob = run_in_target_venv(
                    runtime=runtime,
                    factory_path=factory,
                    case_input=_build_case_input(input_builder, case),
                    run_kind=kind,
                    run_id=run_id,
                    fault_plan=job["plan"] if kind != "CLEAN" else None,
                )
                rec.success = True
                rec.answer = _extract_answer(blob.get("final_state") or {})
                rec.fault_summary = (blob.get("trajectory_summary") or {}).get("fault_injection")
                rec.fault_events = [
                    {k: e.get(k) for k in ("event_type", "layer", "target", "error", "delay_ms") if k in e}
                    for e in (blob.get("events") or [])
                    if isinstance(e, dict) and e.get("event_type") in FAULT_EVENTS
                ]
        except RunnerSpawnError as exc:
            rec.error_type = exc.error_type
            rec.error = str(exc)[:500]
            if exc.error_type in INPUT_ERROR_TYPES:
                abort = (
                    f"接线错误（{exc.error_type}）：图不认识 case_input 的键。\n{exc}\n"
                    f"已中止整个矩阵——请修正 config 中 target.input / cases 后重跑。"
                )
        except Exception as exc:  # noqa: BLE001 — one bad run must not kill the batch
            rec.error = f"{type(exc).__name__}: {exc}"[:500]
            traceback.print_exc()
        rec.duration_ms = int((time.monotonic() - t0) * 1000)

        # assertions (deterministic, from core)
        rec.assertions = evaluate_assertions(matrix, job, rec)

        with jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"phase": "run", **rec.to_dict()}, ensure_ascii=False) + "\n")
        records.append(rec)
        mark = "OK " if rec.success else "FAIL"
        extra = f"  err={rec.error[:90]}" if not rec.success else ""
        log(f"[run {i}/{len(jobs)}] {mark} {key}  ({rec.duration_ms}ms){extra}")
        if abort:
            log(f"[abort] {abort}")
            break

    if proxy is not None:
        proxy.stop()

    if abort:
        raise SystemExit(2)

    # ---- consolidate history ---------------------------------------------
    # Merge historical JSONL records with this execution's; the latest
    # record per (block, case, kind, trial) wins — superseded failed
    # attempts (e.g. from a config bug fixed mid-matrix) drop out and all
    # metrics are computed over the full, deduplicated run set.
    records = _consolidate_jsonl(jsonl)

    # ---- judge phase ----------------------------------------------------
    if judge is not None:
        todo = [r for r in records if r.run_kind in ("CLEAN", "FAULTED")
                and r.answer and r.judge_score is None]
        log(f"[judge] {len(todo)} answers to score")
        for n, r in enumerate(todo, 1):
            result = judge.score_answer(query=r.query, answer=r.answer)
            if result is not None:
                r.judge_score = result.score
                r.judge_reason = result.reason
            else:
                r.judge_error = (judge.last_error or "unavailable")[:200]
            log(f"[judge {n}/{len(todo)}] {r.run_id[:44]} -> {r.judge_score}")
        _rewrite_jsonl(jsonl, records)

    return aggregate(matrix, records)


def _iter_jsonl(jsonl: Path) -> list[dict[str, Any]]:
    if not jsonl.exists():
        return []
    return [json.loads(l) for l in jsonl.read_text(encoding="utf-8").splitlines() if l.strip()]


def _consolidate_jsonl(jsonl: Path) -> list[RunRecord]:
    """Deduplicate JSONL history: latest record per run key wins."""
    latest: dict[tuple, dict[str, Any]] = {}
    order: list[tuple] = []
    for d in _iter_jsonl(jsonl):
        if d.get("phase") != "run":
            continue
        key = (d["block"], d["case_id"], d["run_kind"], d["trial"])
        if key not in latest:
            order.append(key)
        latest[key] = d
    records = []
    valid = set(RunRecord.__dataclass_fields__)
    for key in order:
        d = {k: v for k, v in latest[key].items() if k in valid and k != "phase"}
        records.append(RunRecord(**d))
    _rewrite_jsonl(jsonl, records)
    return records


def load_records_consolidated(jsonl: Path) -> list[RunRecord]:
    """Public loader: read a results JSONL and return deduplicated records."""
    return _consolidate_jsonl(jsonl)


def recalc_assertions(matrix: dict[str, Any], records: list[RunRecord]) -> int:
    """Re-evaluate deterministic assertions for already-executed runs.

    Useful when a matrix gained new assertions after the runs were recorded:
    the answer / fault events are already in the JSONL, so no LLM re-run is needed.
    Returns the number of records whose assertions were refreshed.
    """
    cases = {c["id"]: c for c in matrix.get("cases", [])}
    jobs_by_case = {}
    for c in matrix.get("cases", []):
        jobs_by_case[c["id"]] = {"case": c}
    changed = 0
    for rec in records:
        case = cases.get(rec.case_id)
        if not case or not case.get("assertions"):
            continue
        before = rec.assertions
        rec.assertions = evaluate_assertions(matrix, jobs_by_case[rec.case_id], rec)
        if rec.assertions != before:
            changed += 1
    return changed


def records_from_dicts(dicts: list[dict[str, Any]]) -> list[RunRecord]:
    """Rebuild RunRecord objects from JSONL-loaded dicts (unknown keys dropped)."""
    valid = set(RunRecord.__dataclass_fields__) | {"phase"}
    out = []
    for d in dicts:
        if d.get("phase") == "run":
            d = {k: v for k, v in d.items() if k in valid and k != "phase"}
        else:
            d = {k: v for k, v in d.items() if k in valid}
        out.append(RunRecord(**d))
    return out


def _build_case_input(builder: Any, case: dict[str, Any]) -> dict[str, Any]:
    """Render the config's ``target.input`` template for one case."""
    if isinstance(builder, str):
        builder = {"query": builder}
    rendered = json.loads(json.dumps(builder, ensure_ascii=False).replace("{query}", case["query"]))
    return rendered


def _extract_answer(final_state: dict[str, Any]) -> str:
    from agentlab.scoring.deterministic import _extract_answer
    return _extract_answer(final_state or {})


def _rewrite_jsonl(jsonl: Path, records: list[RunRecord]) -> None:
    """Persist the (consolidated) record set back to the JSONL file."""
    jsonl.write_text(
        "\n".join(json.dumps({"phase": "run", **r.to_dict()}, ensure_ascii=False) for r in records)
        + ("\n" if records else ""),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# assertions (deterministic; delegates to core's rule engine via adapters)
# ---------------------------------------------------------------------------

def evaluate_assertions(matrix: dict[str, Any], job: dict[str, Any], rec: RunRecord) -> list[dict[str, Any]]:
    """Evaluate a case's ``assertions`` list against the run record."""
    from agentlab.scoring.deterministic import _evaluate_assertion

    assertions = job["case"].get("assertions")
    if not assertions:
        return []
    summary = {
        "final_state": _final_state_for_assertions(rec),
        "fault_injection": rec.fault_summary or {},
        "events": rec.fault_events,
    }
    run = _LiteRun(trajectory_summary=summary, duration_ms=rec.duration_ms)
    events = [_LiteEvent(**{k: e.get(k) for k in ("event_type", "tool_name", "node_name")})
              for e in rec.fault_events]
    results = []
    for a in assertions:
        passed, reason = _evaluate_assertion(a, run, events)
        results.append({"assertion": a.get("type"), "passed": passed, "reason": reason})
    return results


def _final_state_for_assertions(rec: RunRecord) -> dict[str, Any]:
    """Rebuild enough of final_state for state_* assertions from the record.

    The full final_state is not stored in the JSONL (size); we re-derive the
    common projections: answer text under known keys.
    """
    fs: dict[str, Any] = {}
    if rec.answer:
        fs["messages"] = [{"content": rec.answer}]
        fs["answer"] = rec.answer
    return fs


@dataclass
class _LiteRun:
    trajectory_summary: dict[str, Any]
    duration_ms: int


@dataclass
class _LiteEvent:
    event_type: str = ""
    tool_name: str | None = None
    node_name: str | None = None


# ---------------------------------------------------------------------------
# metrics aggregation
# ---------------------------------------------------------------------------

def aggregate(matrix: dict[str, Any], records: list[RunRecord]) -> dict[str, Any]:
    by = {(r.block, r.case_id, r.run_kind, r.trial): r for r in records}

    cleans = [r for r in records if r.run_kind == "CLEAN"]
    faulted = [r for r in records if r.run_kind == "FAULTED"]
    mitigated = [r for r in records if r.run_kind == "MITIGATED"]
    non_clean = faulted + mitigated

    def pct(n: int, d: int) -> float | None:
        return round(n / d, 3) if d else None

    hit = sum(1 for r in non_clean if any(e["event_type"] == "fault_hit" for e in r.fault_events))
    graceful = sum(1 for r in faulted
                   if r.success and (r.judge_score is None or r.judge_score >= 3))
    def _is_recovered(r: RunRecord) -> bool:
        return ((r.fault_summary or {}).get("recovered") is True
                or (r.success and any(e["event_type"] == "recovery_retry" for e in r.fault_events)))

    # ── 软/硬故障分层 ──────────────────────────────────────────────────────────
    # 软故障（empty_result / bad_output 等返回值类）不抛异常，没有"重试恢复"语义；
    # 把它们计入恢复率分母会稀释指标（如 3/6=50%），与仅注入硬故障的矩阵不可比。
    # 判定依据：run 所属 fault_plan 在 matrix 里的所有 fault type 是否都是软故障。
    SOFT_FAULT_TYPES = {"empty_result", "empty", "bad_output", "bad_fields"}
    soft_types = set()
    for _fp in (matrix.get("fault_plans") or {}).values():
        for _f in _fp.get("faults", []):
            soft_types.add(_f.get("type"))

    def _is_soft_run(r: RunRecord) -> bool:
        # 该 run 的 fault_plan 仅含软故障类型（且非 CLEAN）→ 软故障 run
        plan = (matrix.get("fault_plans") or {}).get(r.fault_plan) or {}
        types = {f.get("type") for f in plan.get("faults", [])}
        return bool(types) and types.issubset(SOFT_FAULT_TYPES)

    mitigated_hard = [r for r in mitigated if not _is_soft_run(r)]
    mitigated_soft = [r for r in mitigated if _is_soft_run(r)]
    recovered = sum(1 for r in mitigated if _is_recovered(r))          # 原口径（向后兼容）
    recovered_hard = sum(1 for r in mitigated_hard if _is_recovered(r)) # 硬故障口径（可比）

    latencies = []
    for r in mitigated:
        c = by.get((r.block, r.case_id, "CLEAN", r.trial))
        if c and c.success and r.success:
            latencies.append(r.duration_ms - c.duration_ms)

    gaps, per_case = [], []
    for r in faulted:
        c = by.get((r.block, r.case_id, "CLEAN", r.trial))
        if c and r.judge_score is not None and c.judge_score is not None:
            gaps.append(c.judge_score - r.judge_score)
            per_case.append({"case": r.case_id, "block": r.block,
                             "clean": c.judge_score, "faulted": r.judge_score})

    assert_total = sum(len(r.assertions) for r in records)
    assert_passed = sum(1 for r in records for a in r.assertions if a["passed"])

    return {
        "total_runs": len(records),
        "failed_runs": sum(1 for r in records if not r.success),
        "injection_hit_rate": pct(hit, len(non_clean)),
        "clean_success_rate": pct(sum(1 for r in cleans if r.success), len(cleans)),
        "faulted_propagation_rate": pct(sum(1 for r in faulted if not r.success), len(faulted)),
        "faulted_graceful_rate": pct(graceful, len(faulted)),
        # 原口径：所有 MITIGATED run 进分母（含不抛异常的软故障）——保留兼容
        "mitigated_recovery_rate": pct(recovered, len(mitigated)),
        # 可比口径：仅抛异常的硬故障进分母，与"仅注入硬故障"的矩阵（如 Java）可比
        "mitigated_recovery_rate_hard": pct(recovered_hard, len(mitigated_hard)),
        "recovery_breakdown": {
            "hard": {"total": len(mitigated_hard), "recovered": recovered_hard,
                     "note": "抛异常类故障（429/连接失败/超时），有重试恢复语义"},
            "soft": {"total": len(mitigated_soft),
                     "note": "返回值类故障（空检索/畸形输出），不抛异常、无重试语义，不计入恢复率"},
        },
        "recovery_latency_overhead_ms": {
            "mean": round(sum(latencies) / len(latencies)) if latencies else None,
            "max": max(latencies) if latencies else None,
            "n": len(latencies),
        },
        "degradation_quality_gap": {
            "mean": round(sum(gaps) / len(gaps), 2) if gaps else None,
            "n": len(gaps),
            "per_case": per_case,
        },
        "assertions": {"total": assert_total, "passed": assert_passed},
    }


# ---------------------------------------------------------------------------
# agentlab init — target-project onboarding wizard
# ---------------------------------------------------------------------------

def init_target(target_dir: str | Path, out_path: str | Path | None = None) -> Path:
    """Scan a target agent project and generate a starter matrix config."""
    root = Path(target_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")

    # 1) venv python
    venv = None
    for cand in (root / ".venv", root / "venv"):
        for py in ("Scripts/python.exe", "bin/python"):
            if (cand / py).exists():
                venv = (cand / py).resolve().as_posix()
                break
        if venv:
            break

    # 2) graph factory candidates
    factories: list[str] = []
    seen: set[Path] = set()
    for py in sorted(root.rglob("*.py")):
        if any(seg in py.parts for seg in (".venv", "venv", "node_modules", "__pycache__", ".git")):
            continue
        try:
            text = py.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "StateGraph(" not in text:
            continue
        if py in seen:
            continue
        seen.add(py)
        module = py.relative_to(root).with_suffix("").as_posix().replace("/", ".")
        for fn in ("build_graph", "_build_graph"):
            if f"def {fn}" in text:
                factories.append(f"{module}:{fn}")
    if not factories:
        # fall back: any StateGraph( file with a module-level graph var
        for py, text in ((p, p.read_text(encoding="utf-8", errors="ignore")) for p in sorted(seen)):
            module = py.relative_to(root).with_suffix("").as_posix().replace("/", ".")
            factories.append(f"{module}:<导出图的变量名，请手改>")

    # 3) .env
    env_file = (root / ".env").exists() and (root / ".env").resolve().as_posix() or ""

    config = {
        "$schema": "agentlab-experiment-matrix-v1",
        "target": {
            "name": root.name,
            "factory": factories[0] if factories else "<请填写 graph factory，如 app.graph:build_graph>",
            "venv_python": venv or "<请填写目标 venv 的 python 路径>",
            "cwd": root.as_posix(),
            "env_file": env_file,
            "timeout_seconds": 240,
        },
        "trials": 1,
        "cases": [
            {"id": "case_1", "group": "main", "query": "示例问题（请替换成真实评测问题）"},
            {"id": "case_2", "group": "main", "query": "第二个示例问题"},
        ],
        "fault_plans": {
            "F1_model_429": {"faults": [{
                "id": "f1", "layer": "model", "type": "rate_limit",
                "error_message": "Rate limit exceeded (429, injected by AgentLab)",
                "target": {}, "times": 1,
            }]},
            "F2_tool_conn_err": {"faults": [{
                "id": "f2", "layer": "tool", "type": "connection_error",
                "error_message": "Connection reset by peer (injected by AgentLab)",
                "target": {"tool": "<工具名>"}, "times": 1,
            }]},
        },
        "blocks": [
            {"id": "A", "fault_plan": "F1_model_429", "case_groups": ["main"]},
        ],
        "judge": {"model": "qwen-flash"},
    }

    out = Path(out_path) if out_path else Path.cwd() / f"agentlab_matrix_{root.name}.json"
    out.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return out

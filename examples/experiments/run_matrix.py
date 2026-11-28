# -*- coding: utf-8 -*-
"""Execute the 随食出发 fault-injection experiment matrix (docs/experiment_matrix_suishichufa.md).

Phases:
  1. run      — expand blocks × cases × run_kind, spawn the target venv runner,
                append one JSON line per run to results/matrix_results.jsonl
                (resumable: already-recorded runs are skipped).
  2. judge    — score CLEAN / FAULTED answers with an LLM judge (DashScope
                OpenAI-compatible API); degrade-safe (scores become null).
  3. report   — aggregate the 7 metrics into results/summary.json + markdown.

Usage:
    uv run python examples/experiments/run_matrix.py --phase all
    uv run python examples/experiments/run_matrix.py --phase run
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

MATRIX_PATH = HERE / "suishichufa_matrix.json"
RESULTS_DIR = HERE / "results"
RESULTS_JSONL = RESULTS_DIR / "matrix_results.jsonl"
SUMMARY_JSON = RESULTS_DIR / "summary.json"
SUMMARY_MD = RESULTS_DIR / "summary.md"

RUN_KINDS = ("CLEAN", "FAULTED", "MITIGATED")
FAULT_EVENTS = {"fault_hit", "fault_error", "recovery_retry"}


def load_matrix() -> dict[str, Any]:
    return json.loads(MATRIX_PATH.read_text(encoding="utf-8"))


def load_env(path: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def extract_answer(final_state: dict[str, Any]) -> str:
    msgs = final_state.get("messages") or []
    if msgs:
        last = msgs[-1]
        content = last.get("content") if isinstance(last, dict) else getattr(last, "content", None)
        if isinstance(content, list):
            content = " ".join(
                p.get("text", "") if isinstance(p, dict) else str(p) for p in content
            )
        if content:
            return str(content)
    for k in ("summary", "answer", "output", "response"):
        if final_state.get(k):
            return str(final_state[k])
    return ""


# ---------------------------------------------------------------- phase 1


def run_matrix(matrix: dict[str, Any]) -> None:
    from apps.worker.agentlab_worker.executor import GraphLoadError, RuntimeSpec, spawn_runner

    tgt = matrix["target"]
    runtime = RuntimeSpec(
        venv_python=tgt["venv_python"],
        cwd=tgt["cwd"],
        env_file=tgt["env_file"],
        timeout=tgt["timeout_seconds"],
    )
    trials = matrix.get("trials", 1)

    done_keys: set[str] = set()
    if RESULTS_JSONL.exists():
        for line in RESULTS_JSONL.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
                if rec.get("phase") == "run":
                    done_keys.add(f"{rec['block']}|{rec['case_id']}|{rec['run_kind']}|{rec['trial']}")
            except Exception:
                pass

    jobs: list[tuple[str, str, dict[str, Any], dict[str, Any], str, int]] = []
    for block in matrix["blocks"]:
        plan = matrix["fault_plans"][block["fault_plan"]]
        cases = [c for c in matrix["cases"] if c["group"] in block["case_groups"]]
        for case in cases:
            for kind in RUN_KINDS:
                for trial in range(1, trials + 1):
                    jobs.append((block["id"], block["fault_plan"], plan, case, kind, trial))

    total = len(jobs)
    print(f"[run] {total} runs total, {len(done_keys)} already done", flush=True)
    RESULTS_DIR.mkdir(exist_ok=True)

    n_fail = 0
    for i, (block_id, plan_name, plan, case, kind, trial) in enumerate(jobs, 1):
        key = f"{block_id}|{case['id']}|{kind}|{trial}"
        if key in done_keys:
            print(f"[run {i}/{total}] SKIP {key}", flush=True)
            continue
        run_id = f"mx-{block_id.lower()}-{case['id']}-{kind.lower()}-t{trial}-{uuid.uuid4().hex[:6]}"
        rec: dict[str, Any] = {
            "phase": "run",
            "run_id": run_id,
            "block": block_id,
            "fault_plan": plan_name,
            "case_id": case["id"],
            "case_group": case["group"],
            "query": case["query"],
            "run_kind": kind,
            "trial": trial,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        t0 = time.monotonic()
        try:
            result = spawn_runner(
                runtime=runtime,
                factory_path=tgt["factory"],
                kwargs={},
                # 目标图从 messages[-1].content / state["user_prompt"] 读取用户输入，
                # 不认识 "query" 键 —— 必须按 LangGraph 消息格式传入
                case_input={"messages": [{"role": "user", "content": case["query"]}]},
                run_kind=kind,
                run_id=run_id,
                agent_version_id="matrix-v1",
                fault_plan=plan if kind != "CLEAN" else None,
            )
            rec["success"] = bool(result.get("success", result.get("final_state") is not None))
            rec["final_state_keys"] = sorted((result.get("final_state") or {}).keys())
            rec["answer"] = extract_answer(result.get("final_state") or {})
            rec["fault_summary"] = result.get("fault_summary")
            rec["fault_events"] = [
                {k: e.get(k) for k in ("event_type", "layer", "target", "error", "delay_ms") if k in e}
                for e in (result.get("trajectory") or [])
                if isinstance(e, dict) and e.get("event_type") in FAULT_EVENTS
            ]
        except GraphLoadError as exc:
            rec["success"] = False
            rec["error"] = str(exc)[:500]
            rec["fault_events"] = []
        except Exception as exc:  # noqa: BLE001 — one bad run must not kill the batch
            rec["success"] = False
            rec["error"] = f"{type(exc).__name__}: {exc}"[:500]
            rec["fault_events"] = []
            traceback.print_exc()
        rec["duration_ms"] = int((time.monotonic() - t0) * 1000)
        n_fail += 0 if rec["success"] else 1

        with RESULTS_JSONL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        mark = "OK " if rec["success"] else "FAIL"
        print(
            f"[run {i}/{total}] {mark} {key}  ({rec['duration_ms']}ms)"
            + (f"  err={rec.get('error', '')[:80]}" if not rec["success"] else ""),
            flush=True,
        )

    print(f"[run] done: {total} planned, {n_fail} failed runs recorded", flush=True)


# ---------------------------------------------------------------- phase 2


JUDGE_PROMPT = """你是烹饪助手回答质量的评委。给定用户问题和助手回答，按 1-5 打分：
5 = 完整、准确地回答了问题（菜谱/营养/清单等），内容具体可用
4 = 基本回答了问题，略有缺漏
3 = 部分有用，或以可接受的方式说明了无法完成的原因（如食材库无此菜、超出服务范围）
2 = 回答空洞、跑题或明显编造
1 = 完全没用/错误/报错原文直接抛给用户
只输出 JSON：{{"score": <1-5>, "reason": "<一句话>"}}

用户问题：{query}

助手回答：{answer}"""


def judge_answers(matrix: dict[str, Any], env: dict[str, str]) -> None:
    import httpx

    api_key = env.get("DASHSCOPE_API_KEY")
    base = (env.get("DASHSCOPE_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
    if not api_key:
        print("[judge] no DASHSCOPE_API_KEY — scores left null")
        return
    model = os.environ.get("AGENTLAB_JUDGE_MODEL", "qwen-flash")

    recs = [json.loads(l) for l in RESULTS_JSONL.read_text(encoding="utf-8").splitlines()]
    todo = [r for r in recs if r["phase"] == "run" and r["run_kind"] in ("CLEAN", "FAULTED")
            and r.get("answer") and r.get("judge_score") is None]
    print(f"[judge] {len(todo)} answers to score (model={model})")

    scored = 0
    with httpx.Client(timeout=60) as client:
        for i, r in enumerate(recs):
            if not (r["phase"] == "run" and r["run_kind"] in ("CLEAN", "FAULTED")
                    and r.get("answer") and r.get("judge_score") is None):
                continue
            try:
                resp = client.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": JUDGE_PROMPT.format(
                            query=r["query"], answer=r["answer"][:3000])}],
                        "temperature": 0,
                    },
                )
                data = resp.json()
                text = data["choices"][0]["message"]["content"]
                # 宽松解析：不依赖 key 访问，直接正则抓分数（模型可能带 ```json 包裹/转义）
                import re as _re
                m = _re.search(r'[\"\\]*score[\"\\]*\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)', text)
                if not m:
                    raise ValueError(f"no score in judge output: {text[:120]}")
                r["judge_score"] = float(m.group(1))
                rm = _re.search(r'[\"\\]*reason[\"\\]*\s*[:：]\s*[\"\\]*([^\"\\}]+)', text)
                r["judge_reason"] = (rm.group(1) if rm else "")[:200]
                scored += 1
            except Exception as exc:  # noqa: BLE001 — judge is degrade-safe
                r["judge_score"] = None
                r["judge_error"] = f"{type(exc).__name__}: {exc}"[:200]
            print(f"[judge {scored}/{len(todo)}] {r['run_id'][:40]} -> {r.get('judge_score')}", flush=True)

    RESULTS_JSONL.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8"
    )
    print(f"[judge] done, {scored} scored, {sum(1 for r in todo if r.get('judge_score') is None)} failed")


# ---------------------------------------------------------------- phase 3


def report(matrix: dict[str, Any]) -> dict[str, Any]:
    recs = [json.loads(l) for l in RESULTS_JSONL.read_text(encoding="utf-8").splitlines()
            if l.strip()]
    runs = [r for r in recs if r.get("phase") == "run"]
    by = {(r["block"], r["case_id"], r["run_kind"], r["trial"]): r for r in runs}

    non_clean = [r for r in runs if r["run_kind"] != "CLEAN"]
    cleans = [r for r in runs if r["run_kind"] == "CLEAN"]
    faulted = [r for r in runs if r["run_kind"] == "FAULTED"]
    mitigated = [r for r in runs if r["run_kind"] == "MITIGATED"]

    def pct(n: int, d: int) -> float | None:
        return round(n / d, 3) if d else None

    hit = sum(1 for r in non_clean if any(e["event_type"] == "fault_hit" for e in r.get("fault_events", [])))
    clean_ok = sum(1 for r in cleans if r["success"])
    propagated = sum(1 for r in faulted if not r["success"])
    graceful = sum(
        1 for r in faulted
        if r["success"] and (r.get("judge_score") or 0) >= 3
    )
    recovered = sum(
        1 for r in mitigated
        if (r.get("fault_summary") or {}).get("recovered") is True
        or (r["success"] and any(e["event_type"] == "recovery_retry" for e in r.get("fault_events", [])))
    )

    latencies = []
    for r in mitigated:
        c = by.get((r["block"], r["case_id"], "CLEAN", r["trial"]))
        if c and c["success"] and r["success"]:
            latencies.append(r["duration_ms"] - c["duration_ms"])

    gaps = []
    for r in faulted:
        c = by.get((r["block"], r["case_id"], "CLEAN", r["trial"]))
        if c and r.get("judge_score") is not None and c.get("judge_score") is not None:
            gaps.append(c["judge_score"] - r["judge_score"])

    summary = {
        "total_runs": len(runs),
        "failed_runs": sum(1 for r in runs if not r["success"]),
        "injection_hit_rate": pct(hit, len(non_clean)),
        "clean_success_rate": pct(clean_ok, len(cleans)),
        "faulted_propagation_rate": pct(propagated, len(faulted)),
        "faulted_graceful_rate": pct(graceful, len(faulted)),
        "mitigated_recovery_rate": pct(recovered, len(mitigated)),
        "recovery_latency_overhead_ms": {
            "mean": round(sum(latencies) / len(latencies)) if latencies else None,
            "max": max(latencies) if latencies else None,
            "n": len(latencies),
        },
        "degradation_quality_gap": {
            "mean": round(sum(gaps) / len(gaps), 2) if gaps else None,
            "n": len(gaps),
            "per_case": [
                {"case": r["case_id"], "clean": by[(r["block"], r["case_id"], "CLEAN", r["trial"])].get("judge_score"),
                 "faulted": r.get("judge_score")}
                for r in faulted
                if (c := by.get((r["block"], r["case_id"], "CLEAN", r["trial"])))
                and r.get("judge_score") is not None and c.get("judge_score") is not None
            ],
        },
    }

    RESULTS_DIR.mkdir(exist_ok=True)
    SUMMARY_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 随食出发故障注入实验结果", "", f"- 总 run 数：{summary['total_runs']}（失败 {summary['failed_runs']}）", ""]
    for k, v in summary.items():
        if k in ("total_runs", "failed_runs", "degradation_quality_gap", "recovery_latency_overhead_ms"):
            continue
        lines.append(f"- **{k}**：{v}")
    lo = summary["recovery_latency_overhead_ms"]
    lines.append(f"- **recovery_latency_overhead_ms**：mean={lo['mean']}ms max={lo['max']}ms (n={lo['n']})")
    dq = summary["degradation_quality_gap"]
    lines.append(f"- **degradation_quality_gap**：mean={dq['mean']} (n={dq['n']})")
    for pc in dq.get("per_case", []):
        lines.append(f"  - {pc['case']}: clean={pc['clean']} faulted={pc['faulted']}")
    lines.append("")
    lines.append("## 逐 run 明细")
    lines.append("| block | case | kind | ok | dur(ms) | hit | judge | 摘要 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in runs:
        hit_n = sum(1 for e in r.get("fault_events", []) if e["event_type"] == "fault_hit")
        note = (r.get("error") or (r.get("fault_summary") and json.dumps(r["fault_summary"], ensure_ascii=False)) or "")[:60]
        lines.append(
            f"| {r['block']} | {r['case_id']} | {r['run_kind']} | {'✅' if r['success'] else '❌'} "
            f"| {r['duration_ms']} | {hit_n} | {r.get('judge_score', '-')} | {note} |"
        )
    SUMMARY_MD.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[report] written: {SUMMARY_JSON.name}, {SUMMARY_MD.name}")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["run", "judge", "report", "all"], default="all")
    args = ap.parse_args()
    matrix = load_matrix()
    if args.phase in ("run", "all"):
        run_matrix(matrix)
    if args.phase in ("judge", "all"):
        env = load_env(matrix["target"]["env_file"])
        judge_answers(matrix, env)
    if args.phase in ("report", "all"):
        report(matrix)


if __name__ == "__main__":
    main()

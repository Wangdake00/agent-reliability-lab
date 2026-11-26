"""Render a self-contained HTML report from real experiment data.

Only standard-library dependencies are used so the report can be generated in
CI or locally without extra packages. 数据全部来自真实 run / score 聚合，
不使用占位值。
"""

from __future__ import annotations

import html
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _metric_cards(metrics: dict[str, Any]) -> str:
    cards = [
        ("任务通过率", _pct(metrics.get("pass_rate"))),
        ("故障恢复率", _pct(metrics.get("fault_recovery_rate"))),
        ("故障传播率", _pct(metrics.get("fault_propagation_rate"))),
        ("Flaky Rate", _pct(metrics.get("flaky_rate"))),
        ("重放一致率", _pct(metrics.get("replay_consistency_rate"))),
        ("P95 时延", f"{metrics.get('p95_duration_ms', 0)} ms"),
        ("平均成本", f"${float(metrics.get('avg_cost_usd', 0.0)):.6f}"),
    ]
    return "".join(
        f"""
        <div class="card">
          <div class="card-label">{html.escape(label)}</div>
          <div class="card-value">{html.escape(value)}</div>
        </div>"""
        for label, value in cards
    )


def _per_case_rows(per_case: list[dict[str, Any]]) -> str:
    rows = []
    for item in per_case:
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(item.get('case_id', ''))[:12])}…</td>"
            f"<td>{html.escape(str(item.get('run_kind', '')))}</td>"
            f"<td>{html.escape(str(item.get('status', '')))}</td>"
            f"<td>{item.get('trials_total', 0)}</td>"
            f"<td>{item.get('trials_passed', 0)}</td>"
            f"<td>{item.get('trials_failed', 0)}</td>"
            "</tr>"
        )
    return "".join(rows) or "<tr><td colspan='6'>无数据</td></tr>"


def _run_rows(runs: list[dict[str, Any]]) -> str:
    rows = []
    for run in runs:
        fault = run.get("fault_injection") or {}
        rows.append(
            "<tr>"
            f"<td class='mono'>{html.escape(str(run.get('id', ''))[:10])}…</td>"
            f"<td>{html.escape(str(run.get('run_kind', '')))}</td>"
            f"<td>{html.escape(str(run.get('status', '')))}</td>"
            f"<td>{run.get('duration_ms') if run.get('duration_ms') is not None else '—'}</td>"
            f"<td>{'是' if fault.get('recovered') else '否'}</td>"
            f"<td>{'是' if fault.get('propagated') else '否'}</td>"
            "</tr>"
        )
    return "".join(rows) or "<tr><td colspan='6'>无数据</td></tr>"


def _gate_block(gate: dict[str, Any] | None) -> str:
    if not gate:
        return ""
    passed = bool(gate.get("gate_passed"))
    failures = gate.get("gate_failures") or []
    cls = "pass" if passed else "fail"
    label = "PASS" if passed else "FAIL"
    items = "".join(f"<li>{html.escape(str(item))}</li>" for item in failures)
    return f"""
    <section class="gate {cls}">
      <h2>质量门禁：{label}</h2>
      <p>overall_status = <strong>{html.escape(str(gate.get('overall_status', '')))}</strong></p>
      {f"<ul>{items}</ul>" if items else "<p>未发现回归项。</p>"}
    </section>
    """


def render_report(
    path: str | Path,
    *,
    title: str,
    metrics: dict[str, Any],
    per_case: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    gate: dict[str, Any] | None = None,
    notes: list[str] | None = None,
) -> Path:
    """Write a standalone HTML report and return its path."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    generated = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    note_list = "".join(f"<li>{html.escape(item)}</li>" for item in (notes or []))

    document = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)}</title>
<style>
  :root {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: #f6f8fb; color: #0f172a;
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
                      "Microsoft YaHei", sans-serif; }}
  main {{ max-width: 1080px; margin: 0 auto; padding: 40px 24px 64px; }}
  h1 {{ font-size: 30px; margin: 0 0 6px; letter-spacing: -0.02em; }}
  .sub {{ color: #64748b; font-size: 14px; margin-bottom: 28px; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 12px; margin-bottom: 28px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px; }}
  .card-label {{ color: #64748b; font-size: 12px; }}
  .card-value {{ font-size: 24px; font-weight: 700; margin-top: 6px; }}
  section {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 14px;
             padding: 20px; margin-bottom: 20px; }}
  h2 {{ font-size: 17px; margin: 0 0 14px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ text-align: left; color: #64748b; font-weight: 600; padding: 8px 10px;
        background: #f8fafc; border-bottom: 1px solid #e2e8f0; }}
  td {{ padding: 8px 10px; border-bottom: 1px solid #f1f5f9; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; color: #64748b; }}
  .gate.pass {{ border-color: #86efac; background: #f0fdf4; }}
  .gate.fail {{ border-color: #fca5a5; background: #fef2f2; }}
  .gate.pass h2 {{ color: #15803d; }}
  .gate.fail h2 {{ color: #b91c1c; }}
  ul {{ margin: 8px 0 0 18px; padding: 0; }}
  li {{ margin: 4px 0; font-size: 13px; }}
  footer {{ color: #94a3b8; font-size: 12px; margin-top: 28px; text-align: center; }}
</style>
</head>
<body>
<main>
  <h1>{html.escape(title)}</h1>
  <div class="sub">AgentLab 阶段 3 · 真实实验数据 · 生成于 {generated}</div>

  <div class="cards">{_metric_cards(metrics)}</div>

  {_gate_block(gate)}

  <section>
    <h2>演示用例与覆盖点</h2>
    <ul>{note_list or "<li>无</li>"}</ul>
  </section>

  <section>
    <h2>按用例聚合（每 run_kind 独立统计）</h2>
    <table>
      <thead><tr><th>Case</th><th>Run kind</th><th>状态</th>
      <th>Trials</th><th>Passed</th><th>Failed</th></tr></thead>
      <tbody>{_per_case_rows(per_case)}</tbody>
    </table>
  </section>

  <section>
    <h2>Run 明细</h2>
    <table>
      <thead><tr><th>Run</th><th>Kind</th><th>状态</th><th>耗时 (ms)</th>
      <th>已恢复</th><th>已传播</th></tr></thead>
      <tbody>{_run_rows(runs)}</tbody>
    </table>
  </section>

  <footer>AgentLab — 故障注入 · 受控重放 · 版本回归</footer>
</main>
</body>
</html>
"""
    out.write_text(document, encoding="utf-8")
    return out


__all__ = ["render_report"]

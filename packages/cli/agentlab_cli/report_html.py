"""Self-contained single-file HTML report for standalone experiments.

No JS dependencies, inline CSS only — the file opens correctly from disk,
mail attachments, or a shared drive.
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any


def render_report(
    matrix: dict[str, Any],
    records: list[dict[str, Any]],
    summary: dict[str, Any],
) -> str:
    """Render the full HTML document as a string."""
    tgt = matrix.get("target", {})
    title = html.escape(str(tgt.get("name", "AgentLab 实验报告")))
    findings = _derive_findings(records, summary)

    parts = [
        _CSS,
        f"<h1>{title} · 可靠性实验报告</h1>",
        f"<p class='meta'>{html.escape(str(tgt.get('factory', '')))} · "
        f"生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')} · "
        f"共 {summary['total_runs']} runs（失败 {summary['failed_runs']}）</p>",
        _metric_cards(summary),
        _findings_section(findings),
        _gap_section(summary),
        _runs_table(records),
        "</body></html>",
    ]
    head = (
        "<!DOCTYPE html><html lang='zh'><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body>"
    )
    return head + "".join(parts)


_CSS = """
<style>
  :root { --bg:#f8f9fb; --card:#ffffff; --ink:#1f2430; --muted:#6b7280;
          --line:#e5e7eb; --green:#0a7d38; --red:#b42318; --amber:#935000;
          --blue:#175cd3; }
  body { font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         background: var(--bg); color: var(--ink); margin: 0; padding: 32px 4vw; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  h2 { font-size: 16px; margin: 28px 0 10px; }
  .meta { color: var(--muted); font-size: 13px; margin: 0 0 20px; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
           gap: 12px; }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 10px;
          padding: 14px 16px; }
  .card .k { color: var(--muted); font-size: 12px; }
  .card .v { font-size: 24px; font-weight: 600; margin-top: 4px; }
  .card .n { color: var(--muted); font-size: 11px; margin-top: 2px; }
  .good { color: var(--green); } .bad { color: var(--red); } .warn { color: var(--amber); }
  table { width: 100%; border-collapse: collapse; background: var(--card);
          border: 1px solid var(--line); border-radius: 10px; overflow: hidden;
          font-size: 13px; }
  th, td { padding: 8px 10px; border-bottom: 1px solid var(--line); text-align: left;
           vertical-align: top; }
  th { background: #f1f3f7; font-weight: 600; }
  tr:last-child td { border-bottom: none; }
  .pill { display: inline-block; padding: 1px 8px; border-radius: 999px;
          font-size: 11px; font-weight: 600; }
  .pill.ok { background: #e6f4ea; color: var(--green); }
  .pill.no { background: #fdecea; color: var(--red); }
  .pill.wa { background: #fdf3e4; color: var(--amber); }
  .finding { background: var(--card); border: 1px solid var(--line);
             border-left: 4px solid var(--red); border-radius: 8px;
             padding: 10px 14px; margin-bottom: 8px; font-size: 13px; }
  .finding.info { border-left-color: var(--blue); }
  code { background: #f1f3f7; padding: 1px 5px; border-radius: 4px; font-size: 12px; }
  .small { color: var(--muted); font-size: 12px; }
</style>
"""


def _metric_cards(summary: dict[str, Any]) -> str:
    def pct_card(key: str, label: str, note: str, good_when: str = "high") -> str:
        v = summary.get(key)
        if v is None:
            return f"<div class='card'><div class='k'>{label}</div><div class='v'>–</div><div class='n'>{note}</div></div>"
        cls = "good" if (v >= 0.9 if good_when == "high" else v <= 0.1) else (
            "warn" if (v >= 0.7 if good_when == "high" else v <= 0.3) else "bad")
        return (f"<div class='card'><div class='k'>{label}</div>"
                f"<div class='v {cls}'>{v * 100:.1f}%</div><div class='n'>{note}</div></div>")

    lat = summary.get("recovery_latency_overhead_ms") or {}
    gap = summary.get("degradation_quality_gap") or {}
    asr = summary.get("assertions") or {}
    breakdown = summary.get("recovery_breakdown") or {}
    soft = breakdown.get("soft") or {}
    hard = breakdown.get("hard") or {}
    # 恢复率主卡片用硬故障口径（与"仅注入硬故障"的矩阵可比）；软故障单列于 note。
    rec_rate = summary.get("mitigated_recovery_rate_hard")
    rec_note = "抛异常故障注入后重试恢复的比例（软故障不计入分母）"
    if soft.get("total"):
        rec_note += f"；软故障 {soft['total']} 条单列，无重试语义"
    if rec_rate is None:
        rec_card = f"<div class='card'><div class='k'>MITIGATED 恢复率</div><div class='v'>–</div><div class='n'>{rec_note}</div></div>"
    else:
        cls = "good" if rec_rate >= 0.9 else ("warn" if rec_rate >= 0.7 else "bad")
        rec_card = (f"<div class='card'><div class='k'>MITIGATED 恢复率（硬故障）</div>"
                    f"<div class='v {cls}'>{rec_rate * 100:.1f}%</div><div class='n'>{rec_note}</div></div>")
    cards = [
        pct_card("injection_hit_rate", "注入命中率", "平台正确性，期望 100%"),
        pct_card("clean_success_rate", "CLEAN 基线成功率", "不注入故障时的成功率"),
        pct_card("faulted_propagation_rate", "FAULTED 传播率", "异常冲出图外的比例，越低越好", "low"),
        pct_card("faulted_graceful_rate", "FAULTED 优雅降级率", "故障后答案仍可用（judge≥3）"),
        rec_card,
        (f"<div class='card'><div class='k'>恢复延迟开销</div>"
         f"<div class='v'>{lat.get('mean', '–')}<span style='font-size:13px'>ms</span></div>"
         f"<div class='n'>max {lat.get('max', '–')}ms · n={lat.get('n', 0)}（单 trial 下受 LLM 方差影响）</div></div>"),
        (f"<div class='card'><div class='k'>降级质量差</div>"
         f"<div class='v'>{gap.get('mean', '–')}</div>"
         f"<div class='n'>CLEAN − FAULTED 的 judge 分差 · n={gap.get('n', 0)}（越接近 0 越好）</div></div>"),
        (f"<div class='card'><div class='k'>断言通过</div>"
         f"<div class='v'>{(str(asr.get('passed', 0)) + '/' + str(asr.get('total', 0))) if asr.get('total') else '未配置'}</div>"
         f"<div class='n'>确定性断言规则{'（矩阵未配 assertions）' if not asr.get('total') else ''}</div></div>"),
    ]
    return "<div class='cards'>" + "".join(cards) + "</div>"


def _derive_findings(records: list[dict[str, Any]], summary: dict[str, Any]) -> list[dict[str, str]]:
    """Auto-surface the reliability defects this experiment caught."""
    findings: list[dict[str, str]] = []

    for r in records:
        if r["run_kind"] == "FAULTED" and r.get("success") and r.get("judge_score") is not None \
                and r["judge_score"] < 3:
            findings.append({
                "level": "bad",
                "text": (f"<b>优雅降级失效</b> — {r['block']}|{r['case_id']}（{r['fault_plan']}）："
                         f"故障注入后回答不可用（judge {r['judge_score']:.0f} 分）："
                         f"“{html.escape((r.get('answer') or '')[:80])}”"),
            })
    for r in records:
        if r["run_kind"] != "CLEAN" and not (r.get("fault_summary") or {}).get("faults_injected"):
            findings.append({
                "level": "info",
                "text": (f"<b>注入未命中</b> — {r['block']}|{r['case_id']}|{r['run_kind']}："
                         f"case 未触发目标故障点（工具未被调用或路径不同），"
                         f"该 run 不计入命中率评价，但提示 case 覆盖不足。"),
            })
    for r in records:
        failed = [a for a in r.get("assertions", []) if not a.get("passed")]
        if failed:
            findings.append({
                "level": "warn",
                "text": (f"<b>断言未通过</b> — {r['block']}|{r['case_id']}|{r['run_kind']}："
                         + "；".join(html.escape(a["reason"]) for a in failed[:3])),
            })
    return findings[:12]


def _findings_section(findings: list[dict[str, str]]) -> str:
    if not findings:
        return "<h2>关键发现</h2><p class='small'>本轮实验未发现明显的可靠性缺陷。</p>"
    items = "".join(
        f"<div class='finding {'info' if f['level'] == 'info' else ''}'>{f['text']}</div>"
        for f in findings
    )
    return f"<h2>关键发现（平台自动捕获）</h2>{items}"


def _gap_section(summary: dict[str, Any]) -> str:
    per = (summary.get("degradation_quality_gap") or {}).get("per_case") or []
    if not per:
        return ""
    rows = "".join(
        f"<tr><td>{html.escape(p['case'])}</td><td>{p['block']}</td>"
        f"<td>{p['clean']}</td><td>{p['faulted']}</td>"
        f"<td class=\"{'good' if p['clean'] - p['faulted'] <= 0 else 'warn'}\">"
        f"{round(p['clean'] - p['faulted'], 1)}</td></tr>"
        for p in per
    )
    return ("<h2>降级质量对比（CLEAN vs FAULTED judge 分）</h2><table>"
            "<tr><th>case</th><th>block</th><th>clean</th><th>faulted</th><th>差值</th></tr>"
            f"{rows}</table>")


def _runs_table(records: list[dict[str, Any]]) -> str:
    rows = []
    for r in records:
        hit_n = sum(1 for e in r.get("fault_events", []) if e.get("event_type") == "fault_hit")
        ok = r.get("success")
        ok_pill = "<span class='pill ok'>成功</span>" if ok else "<span class='pill no'>失败</span>"
        judge = (f"{r['judge_score']:.0f}" if r.get("judge_score") is not None else "–")
        note = r.get("error") or json.dumps(r.get("fault_summary") or {}, ensure_ascii=False)
        note = html.escape(note[:70])
        fa = r.get("fault_summary") or {}
        inj = fa.get("faults_injected")
        inj_s = f"{inj}" if inj is not None else "–"
        rows.append(
            f"<tr><td>{r['block']}</td><td>{html.escape(r['case_id'])}</td>"
            f"<td>{r['run_kind']}</td><td>{ok_pill}</td>"
            f"<td>{r['duration_ms']}</td><td>{inj_s}</td><td>{hit_n}</td>"
            f"<td>{judge}</td><td class='small'>{note}</td></tr>"
        )
    return ("<h2>逐 run 明细</h2><table>"
            "<tr><th>block</th><th>case</th><th>kind</th><th>状态</th><th>耗时ms</th>"
            "<th>注入</th><th>hit</th><th>judge</th><th>备注</th></tr>"
            + "".join(rows) + "</table>")


def write_report(
    matrix: dict[str, Any],
    records: list[dict[str, Any]],
    summary: dict[str, Any],
    out_path: str | Path,
) -> Path:
    out = Path(out_path)
    out.write_text(render_report(matrix, records, summary), encoding="utf-8")
    return out

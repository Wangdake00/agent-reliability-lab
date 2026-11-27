"use client";

import { Fragment, useEffect, useState } from "react";

import {
  ExperimentReport,
  ExperimentSummary,
  RegressionReport,
  captureBaseline,
  compareRegression,
  getExperimentReport,
  listExperiments,
} from "../../lib/api";

function pct(value: unknown): string {
  const n = Number(value);
  return Number.isFinite(n) ? `${(n * 100).toFixed(1)}%` : "—";
}

const METRIC_LABELS: Array<[string, string]> = [
  ["pass_rate", "任务通过率"],
  ["fault_recovery_rate", "故障恢复率"],
  ["fault_propagation_rate", "故障传播率"],
  ["flaky_rate", "结果波动率"],
  ["replay_consistency_rate", "重放一致率"],
  ["p95_duration_ms", "P95 时延（毫秒）"],
  ["avg_cost_usd", "平均成本（美元）"],
];

const STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  queued: "排队中",
  pending: "待运行",
  running: "运行中",
  evaluating: "评估中",
  completed: "已完成",
  passed: "通过",
  failed: "失败",
  cancelled: "已取消",
  timeout: "超时",
  improved: "有改善",
  regressed: "有回归",
  unchanged: "无变化",
};

const RUN_KIND_LABELS: Record<string, string> = {
  clean: "无故障",
  faulted: "故障",
  mitigated: "恢复",
};

export default function ReportsPage() {
  const [experiments, setExperiments] = useState<ExperimentSummary[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [report, setReport] = useState<ExperimentReport | null>(null);
  const [baselineExpId, setBaselineExpId] = useState("");
  const [baselineId, setBaselineId] = useState("");
  const [candidateExpId, setCandidateExpId] = useState("");
  const [regression, setRegression] = useState<RegressionReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [expandedRun, setExpandedRun] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        setExperiments(await listExperiments());
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    })();
  }, []);

  const openReport = async (experimentId: string) => {
    if (!experimentId) return;
    setSelectedId(experimentId);
    setExpandedRun(null);
    setLoading(true);
    setError(null);
    try {
      setReport(await getExperimentReport(experimentId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  const doCaptureBaseline = async () => {
    if (!baselineExpId) return;
    setError(null);
    setNotice(null);
    try {
      const baseline = await captureBaseline(baselineExpId);
      setBaselineId(baseline.id);
      setNotice(`基线已捕获：${baseline.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const doCompare = async () => {
    if (!baselineId || !candidateExpId) {
      setError("请先捕获基线，并选择候选实验");
      return;
    }
    setError(null);
    setNotice(null);
    try {
      setRegression(await compareRegression(baselineId, candidateExpId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <main className="max-w-6xl mx-auto px-6 py-10">
      <div className="mb-6">
        <h1 className="text-2xl font-bold">报告与版本回归</h1>
        <p className="text-slate-500 text-sm">
          实验聚合指标、逐用例明细，以及基线 ↔ 候选版本的回归门禁结论。
        </p>
      </div>

      {error && (
        <div className="mb-4 bg-red-50 border border-red-200 text-red-700 rounded-xl p-4 text-sm">
          {error}
        </div>
      )}
      {notice && (
        <div className="mb-4 bg-emerald-50 border border-emerald-200 text-emerald-700 rounded-xl p-4 text-sm">
          {notice}
        </div>
      )}

      <div className="bg-white border rounded-xl p-4 mb-6 flex flex-wrap items-center gap-3">
        <select
          value={selectedId}
          onChange={(e) => void openReport(e.target.value)}
          className="flex-1 min-w-[280px] border rounded-lg px-3 py-2 text-sm bg-white"
        >
          <option value="">选择实验查看报告</option>
          {experiments.map((exp) => (
            <option key={exp.id} value={exp.id}>
              {exp.name}（{STATUS_LABELS[exp.status] ?? exp.status}）
            </option>
          ))}
        </select>
        <button
          onClick={() => void openReport(selectedId)}
          disabled={!selectedId || loading}
          className="px-4 py-2 border rounded-lg text-sm hover:bg-slate-50 disabled:text-slate-300"
        >
          {loading ? "加载中…" : "刷新报告"}
        </button>
      </div>

      {report && (
        <>
          {report.experiment.error_message && (
            <div className="mb-6 bg-red-50 border border-red-200 text-red-700 rounded-xl p-4 text-sm">
              <div className="font-medium mb-1">实验错误信息</div>
              <div className="break-all">{report.experiment.error_message}</div>
            </div>
          )}

          {(report.flaky_cases ?? []).length > 0 && (
            <div className="mb-6 bg-amber-50 border border-amber-200 text-amber-800 rounded-xl p-4 text-sm">
              <div className="font-medium mb-2">结果波动用例（flaky）</div>
              <div className="flex flex-wrap gap-2">
                {report.flaky_cases.map((caseId) => (
                  <span
                    key={caseId}
                    className="font-mono text-xs bg-white border border-amber-200 rounded px-2 py-0.5 break-all"
                  >
                    {caseId}
                  </span>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
            {METRIC_LABELS.map(([key, label]) => (
              <div key={key} className="bg-white border rounded-xl p-4">
                <div className="text-xs text-slate-500">{label}</div>
                <div className="text-xl font-semibold mt-1">
                  {key.includes("rate")
                    ? pct(report.metrics[key])
                    : String(report.metrics[key] ?? "—")}
                </div>
              </div>
            ))}
            <div className="bg-white border rounded-xl p-4">
              <div className="text-xs text-slate-500">运行通过</div>
              <div className="text-xl font-semibold mt-1">
                {report.scoring.runs_passed ?? 0} / {report.total_runs}
              </div>
            </div>
          </div>

          <section className="bg-white border rounded-xl overflow-hidden mb-6">
            <div className="px-5 py-4 border-b">
              <h2 className="font-semibold">按用例聚合</h2>
            </div>
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-slate-500 text-left">
                <tr>
                  <th className="px-5 py-2.5 font-medium">用例 ID</th>
                  <th className="px-5 py-2.5 font-medium">类型</th>
                  <th className="px-5 py-2.5 font-medium">状态</th>
                  <th className="px-5 py-2.5 font-medium">总轮次</th>
                  <th className="px-5 py-2.5 font-medium">通过轮次</th>
                  <th className="px-5 py-2.5 font-medium">失败轮次</th>
                </tr>
              </thead>
              <tbody>
                {report.per_case.map((row, i) => (
                  <tr key={i} className="border-t">
                    <td className="px-5 py-2.5 text-xs text-slate-500">
                      {String(row.case_id ?? "")}
                    </td>
                    <td className="px-5 py-2.5">
                      {RUN_KIND_LABELS[String(row.run_kind)] ?? String(row.run_kind ?? "")}
                    </td>
                    <td className="px-5 py-2.5">
                      {STATUS_LABELS[String(row.status)] ?? String(row.status ?? "")}
                    </td>
                    <td className="px-5 py-2.5">{String(row.trials_total ?? 0)}</td>
                    <td className="px-5 py-2.5">{String(row.trials_passed ?? 0)}</td>
                    <td className="px-5 py-2.5">{String(row.trials_failed ?? 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="bg-white border rounded-xl overflow-hidden mb-6">
            <div className="px-5 py-4 border-b">
              <h2 className="font-semibold">运行明细</h2>
            </div>
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-slate-500 text-left">
                <tr>
                  <th className="px-5 py-2.5 font-medium">运行 ID</th>
                  <th className="px-5 py-2.5 font-medium">用例 ID</th>
                  <th className="px-5 py-2.5 font-medium">类型</th>
                  <th className="px-5 py-2.5 font-medium">状态</th>
                  <th className="px-5 py-2.5 font-medium">耗时（毫秒）</th>
                  <th className="px-5 py-2.5 font-medium">已恢复</th>
                  <th className="px-5 py-2.5 font-medium">已传播</th>
                </tr>
              </thead>
              <tbody>
                {report.runs.map((run) => {
                  const fault = run.fault_injection ?? {};
                  const expanded = expandedRun === run.id;
                  return (
                    <Fragment key={run.id}>
                      <tr
                        className="border-t hover:bg-slate-50 cursor-pointer"
                        onClick={() => setExpandedRun(expanded ? null : run.id)}
                      >
                        <td className="px-5 py-2.5 text-xs text-slate-400">
                          <span className="inline-block w-3 text-slate-400">
                            {expanded ? "▾" : "▸"}
                          </span>
                          {run.id.slice(0, 12)}…
                        </td>
                        <td className="px-5 py-2.5 text-xs text-slate-500">
                          {run.case_id || "—"}
                        </td>
                        <td className="px-5 py-2.5">
                          {RUN_KIND_LABELS[run.run_kind] ?? run.run_kind}
                        </td>
                        <td className="px-5 py-2.5">
                          {STATUS_LABELS[run.status] ?? run.status}
                        </td>
                        <td className="px-5 py-2.5 text-slate-500">
                          {run.duration_ms != null ? String(run.duration_ms) : "—"}
                        </td>
                        <td className="px-5 py-2.5">
                          {fault.recovered ? "是" : "否"}
                        </td>
                        <td className="px-5 py-2.5">
                          {fault.propagated ? "是" : "否"}
                        </td>
                      </tr>
                      {expanded && (
                        <tr className="border-t bg-slate-50">
                          <td colSpan={7} className="px-8 py-3">
                            {(run.scores ?? []).length === 0 ? (
                              <div className="text-sm text-slate-400">暂无评分</div>
                            ) : (
                              <table className="w-full text-xs">
                                <thead className="text-slate-500 text-left">
                                  <tr>
                                    <th className="py-1 pr-3 font-medium">指标</th>
                                    <th className="py-1 pr-3 font-medium">结果</th>
                                    <th className="py-1 font-medium">原因</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {run.scores.map((score, i) => (
                                    <tr key={`${run.id}-${i}`} className="border-t border-slate-200">
                                      <td className="py-1 pr-3 font-mono">
                                        {score.metric}
                                      </td>
                                      <td
                                        className={`py-1 pr-3 ${
                                          score.passed
                                            ? "text-emerald-600"
                                            : "text-red-600 font-medium"
                                        }`}
                                      >
                                        {score.passed ? "通过" : "失败"}
                                      </td>
                                      <td
                                        className={`py-1 break-all ${
                                          score.passed ? "text-slate-500" : "text-red-700"
                                        }`}
                                      >
                                        {score.reason ?? "—"}
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </section>
        </>
      )}

      <section className="bg-white border rounded-xl p-6">
        <h2 className="font-semibold mb-1">版本回归对比</h2>
        <p className="text-xs text-slate-500 mb-4">
          先将基线实验保存为基线，再选择候选实验运行对比，输出质量门禁结论。
        </p>
        <div className="grid md:grid-cols-2 gap-4 mb-4">
          <div>
            <label className="block text-sm font-medium mb-1">基线实验</label>
            <select
              value={baselineExpId}
              onChange={(e) => setBaselineExpId(e.target.value)}
              className="w-full border rounded-lg px-3 py-2 text-sm bg-white"
            >
              <option value="">选择基线实验</option>
              {experiments.map((exp) => (
                <option key={exp.id} value={exp.id}>
                  {exp.name}
                </option>
              ))}
            </select>
            <button
              onClick={() => void doCaptureBaseline()}
              disabled={!baselineExpId}
              className="mt-2 px-3 py-1.5 border rounded-lg text-sm hover:bg-slate-50 disabled:text-slate-300"
            >
              捕获为基线
            </button>
            {baselineId && (
              <div className="mt-2 text-xs text-emerald-600 break-all">
                基线 ID：{baselineId}
              </div>
            )}
          </div>
          <div>
            <label className="block text-sm font-medium mb-1">候选实验</label>
            <select
              value={candidateExpId}
              onChange={(e) => setCandidateExpId(e.target.value)}
              className="w-full border rounded-lg px-3 py-2 text-sm bg-white"
            >
              <option value="">选择候选实验</option>
              {experiments.map((exp) => (
                <option key={exp.id} value={exp.id}>
                  {exp.name}
                </option>
              ))}
            </select>
            <button
              onClick={() => void doCompare()}
              disabled={!baselineId || !candidateExpId}
              className="mt-2 px-3 py-1.5 bg-brand-600 text-white rounded-lg text-sm hover:bg-brand-700 disabled:bg-slate-300"
            >
              运行对比
            </button>
          </div>
        </div>

        {regression && (
          <div
            className={`rounded-lg p-4 border ${
              regression.gate_passed
                ? "bg-emerald-50 border-emerald-200"
                : "bg-red-50 border-red-200"
            }`}
          >
            <div className="font-semibold">
              质量门禁：{regression.gate_passed ? "通过" : "未通过"}
              <span className="ml-2 text-sm font-normal text-slate-600">
                总体状态：{STATUS_LABELS[regression.overall_status] ?? regression.overall_status}
              </span>
            </div>
            {(regression.gate_failures ?? []).length > 0 && (
              <ul className="mt-2 ml-5 list-disc text-sm text-slate-700">
                {regression.gate_failures.map((f, i) => (
                  <li key={i}>{f}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>
    </main>
  );
}

"use client";

import { useEffect, useState } from "react";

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
  ["flaky_rate", "Flaky Rate"],
  ["replay_consistency_rate", "重放一致率"],
  ["p95_duration_ms", "P95 时延 (ms)"],
  ["avg_cost_usd", "平均成本 ($)"],
];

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
        <h1 className="text-2xl font-bold">Reports &amp; Regression</h1>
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
              {exp.name}（{exp.status}）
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
              <div className="text-xs text-slate-500">Run 通过</div>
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
                  <th className="px-5 py-2.5 font-medium">Case</th>
                  <th className="px-5 py-2.5 font-medium">Kind</th>
                  <th className="px-5 py-2.5 font-medium">状态</th>
                  <th className="px-5 py-2.5 font-medium">Trials</th>
                  <th className="px-5 py-2.5 font-medium">Passed</th>
                  <th className="px-5 py-2.5 font-medium">Failed</th>
                </tr>
              </thead>
              <tbody>
                {report.per_case.map((row, i) => (
                  <tr key={i} className="border-t">
                    <td className="px-5 py-2.5 text-xs text-slate-500">
                      {String(row.case_id ?? "")}
                    </td>
                    <td className="px-5 py-2.5">{String(row.run_kind ?? "")}</td>
                    <td className="px-5 py-2.5">{String(row.status ?? "")}</td>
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
              <h2 className="font-semibold">Run 明细</h2>
            </div>
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-slate-500 text-left">
                <tr>
                  <th className="px-5 py-2.5 font-medium">Run</th>
                  <th className="px-5 py-2.5 font-medium">Kind</th>
                  <th className="px-5 py-2.5 font-medium">状态</th>
                  <th className="px-5 py-2.5 font-medium">耗时 (ms)</th>
                  <th className="px-5 py-2.5 font-medium">已恢复</th>
                  <th className="px-5 py-2.5 font-medium">已传播</th>
                </tr>
              </thead>
              <tbody>
                {report.runs.map((run) => {
                  const fault =
                    (run.fault_injection as Record<string, unknown>) ?? {};
                  return (
                    <tr key={String(run.id)} className="border-t">
                      <td className="px-5 py-2.5 text-xs text-slate-400">
                        {String(run.id).slice(0, 12)}…
                      </td>
                      <td className="px-5 py-2.5">{String(run.run_kind)}</td>
                      <td className="px-5 py-2.5">{String(run.status)}</td>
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
          先把基线实验捕获为 Baseline，再选择候选实验运行对比，输出质量门禁结论。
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
                baseline_id: {baselineId}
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
              质量门禁：{regression.gate_passed ? "PASS" : "FAIL"}
              <span className="ml-2 text-sm font-normal text-slate-600">
                overall = {regression.overall_status}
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

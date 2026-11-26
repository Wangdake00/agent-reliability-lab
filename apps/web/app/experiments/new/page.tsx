"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import {
  AgentInfo,
  AgentVersionInfo,
  FaultPlanInfo,
  TestSuiteInfo,
  createExperiment,
  listAgents,
  listAgentVersions,
  listFaultPlans,
  listSuites,
} from "../../../lib/api";

export default function NewExperimentPage() {
  const router = useRouter();
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [versions, setVersions] = useState<AgentVersionInfo[]>([]);
  const [suites, setSuites] = useState<TestSuiteInfo[]>([]);
  const [plans, setPlans] = useState<FaultPlanInfo[]>([]);

  const [name, setName] = useState("");
  const [agentId, setAgentId] = useState("");
  const [versionId, setVersionId] = useState("");
  const [suiteId, setSuiteId] = useState("");
  const [planId, setPlanId] = useState("");
  const [repeatCount, setRepeatCount] = useState(1);
  const [mitigation, setMitigation] = useState(true);
  const [timeoutSeconds, setTimeoutSeconds] = useState(30);
  const [maxRuns, setMaxRuns] = useState(100);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      try {
        const [a, s, p] = await Promise.all([
          listAgents(),
          listSuites(),
          listFaultPlans(),
        ]);
        setAgents(a);
        setSuites(s);
        setPlans(p);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    })();
  }, []);

  useEffect(() => {
    if (!agentId) {
      setVersions([]);
      setVersionId("");
      return;
    }
    (async () => {
      try {
        const items = await listAgentVersions(agentId);
        setVersions(items);
        setVersionId(items[0]?.id ?? "");
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    })();
  }, [agentId]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !agentId || !versionId || !suiteId) {
      setError("请填写名称，并选择 Agent、版本与测试集");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const created = await createExperiment({
        name: name.trim(),
        agent_id: agentId,
        agent_version_id: versionId,
        suite_id: suiteId,
        fault_plan_id: planId || null,
        repeat_count: repeatCount,
        enable_mitigation: mitigation,
        timeout_seconds: timeoutSeconds,
        budget: { max_runs: maxRuns },
      });
      router.push(`/experiments/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setSubmitting(false);
    }
  };

  const ready = agents.length > 0 && suites.length > 0;

  return (
    <main className="max-w-3xl mx-auto px-6 py-10">
      <Link href="/experiments" className="text-sm text-brand-600 hover:underline">
        ← 返回实验列表
      </Link>
      <div className="mt-3 mb-6">
        <h1 className="text-2xl font-bold">创建实验</h1>
        <p className="text-slate-500 text-sm">
          选择 Agent 版本、测试集与故障计划，展开 Clean / Faulted / Mitigated 运行。
        </p>
      </div>

      {!ready && !error && (
        <div className="bg-amber-50 border border-amber-200 text-amber-700 rounded-xl p-4 text-sm mb-4">
          请先在「Agents」注册 Agent 与版本，并在「Test Suites」创建带用例的测试集。
        </div>
      )}
      {error && (
        <div className="mb-4 bg-red-50 border border-red-200 text-red-700 rounded-xl p-4 text-sm">
          {error}
        </div>
      )}

      <form
        onSubmit={submit}
        className="bg-white border rounded-xl p-6 space-y-5"
      >
        <div>
          <label className="block text-sm font-medium mb-1">实验名称 *</label>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="recipes-reliability-v2"
            className="w-full border rounded-lg px-3 py-2 text-sm"
          />
        </div>

        <div className="grid md:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm font-medium mb-1">Agent *</label>
            <select
              value={agentId}
              onChange={(e) => setAgentId(e.target.value)}
              className="w-full border rounded-lg px-3 py-2 text-sm bg-white"
            >
              <option value="">选择 Agent</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm font-medium mb-1">版本 *</label>
            <select
              value={versionId}
              onChange={(e) => setVersionId(e.target.value)}
              disabled={!agentId}
              className="w-full border rounded-lg px-3 py-2 text-sm bg-white disabled:bg-slate-50"
            >
              <option value="">选择版本</option>
              {versions.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.version_tag}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm font-medium mb-1">测试集 *</label>
            <select
              value={suiteId}
              onChange={(e) => setSuiteId(e.target.value)}
              className="w-full border rounded-lg px-3 py-2 text-sm bg-white"
            >
              <option value="">选择测试集</option>
              {suites.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm font-medium mb-1">故障计划</label>
            <select
              value={planId}
              onChange={(e) => setPlanId(e.target.value)}
              className="w-full border rounded-lg px-3 py-2 text-sm bg-white"
            >
              <option value="">无故障（仅 CLEAN 运行）</option>
              {plans.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} (v{p.version})
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="grid md:grid-cols-3 gap-4">
          <div>
            <label className="block text-sm font-medium mb-1">重复次数</label>
            <input
              type="number"
              min={1}
              max={100}
              value={repeatCount}
              onChange={(e) => setRepeatCount(Number(e.target.value))}
              className="w-full border rounded-lg px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-sm font-medium mb-1">超时（秒）</label>
            <input
              type="number"
              min={1}
              value={timeoutSeconds}
              onChange={(e) => setTimeoutSeconds(Number(e.target.value))}
              className="w-full border rounded-lg px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-sm font-medium mb-1">预算 max_runs</label>
            <input
              type="number"
              min={1}
              value={maxRuns}
              onChange={(e) => setMaxRuns(Number(e.target.value))}
              className="w-full border rounded-lg px-3 py-2 text-sm"
            />
          </div>
        </div>

        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={mitigation}
            onChange={(e) => setMitigation(e.target.checked)}
            className="rounded"
          />
          启用 Mitigated 恢复运行（重试/降级策略）
        </label>

        <button
          type="submit"
          disabled={submitting || !ready}
          className="w-full px-4 py-2.5 bg-brand-600 text-white rounded-lg text-sm font-medium hover:bg-brand-700 disabled:bg-slate-300 disabled:cursor-not-allowed"
        >
          {submitting ? "创建中…" : "创建实验"}
        </button>
      </form>
    </main>
  );
}

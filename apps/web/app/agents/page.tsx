"use client";

import { Fragment, useCallback, useEffect, useState } from "react";

import {
  AgentInfo,
  AgentVersionInfo,
  createAgent,
  createAgentVersion,
  listAgents,
  listAgentVersions,
} from "../../lib/api";

export default function AgentsPage() {
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [versions, setVersions] = useState<Record<string, AgentVersionInfo[]>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [versionTag, setVersionTag] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setAgents(await listAgents());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleVersions = async (agentId: string) => {
    if (expanded === agentId) {
      setExpanded(null);
      return;
    }
    setExpanded(agentId);
    if (!versions[agentId]) {
      try {
        const items = await listAgentVersions(agentId);
        setVersions((prev) => ({ ...prev, [agentId]: items }));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
  };

  const submitAgent = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setError(null);
    setNotice(null);
    try {
      const created = await createAgent({ name: name.trim(), description });
      setNotice(`已注册 Agent：${created.name}`);
      setName("");
      setDescription("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const submitVersion = async (agentId: string) => {
    const tag = (versionTag[agentId] || "").trim();
    if (!tag) return;
    setError(null);
    setNotice(null);
    try {
      await createAgentVersion(agentId, { version_tag: tag });
      setNotice(`已创建版本：${tag}`);
      setVersionTag((prev) => ({ ...prev, [agentId]: "" }));
      const items = await listAgentVersions(agentId);
      setVersions((prev) => ({ ...prev, [agentId]: items }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <main className="max-w-6xl mx-auto px-6 py-10">
      <div className="mb-6">
        <h1 className="text-2xl font-bold">Agents</h1>
        <p className="text-slate-500 text-sm">
          注册被测 Agent 及其版本快照。实验通过「Agent + 版本」定位被测对象。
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

      <form
        onSubmit={submitAgent}
        className="bg-white border rounded-xl p-5 mb-6 flex flex-wrap items-end gap-3"
      >
        <div className="flex-1 min-w-[200px]">
          <label className="block text-xs text-slate-500 mb-1">Agent 名称 *</label>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="suishi-chufa"
            className="w-full border rounded-lg px-3 py-2 text-sm"
          />
        </div>
        <div className="flex-1 min-w-[240px]">
          <label className="block text-xs text-slate-500 mb-1">描述</label>
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="LangGraph 旅行规划 Agent"
            className="w-full border rounded-lg px-3 py-2 text-sm"
          />
        </div>
        <button
          type="submit"
          className="px-4 py-2 bg-brand-600 text-white rounded-lg text-sm font-medium hover:bg-brand-700"
        >
          注册 Agent
        </button>
      </form>

      <div className="bg-white border rounded-xl overflow-hidden">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-slate-500 text-left">
            <tr>
              <th className="px-5 py-3 font-medium">名称</th>
              <th className="px-5 py-3 font-medium">Adapter</th>
              <th className="px-5 py-3 font-medium">创建时间</th>
              <th className="px-5 py-3 font-medium">版本</th>
            </tr>
          </thead>
          <tbody>
            {loading && (
              <tr>
                <td colSpan={4} className="px-5 py-8 text-center text-slate-400">
                  加载中…
                </td>
              </tr>
            )}
            {!loading && agents.length === 0 && (
              <tr>
                <td colSpan={4} className="px-5 py-8 text-center text-slate-400">
                  暂无 Agent，先在上方注册。
                </td>
              </tr>
            )}
            {agents.map((agent) => (
              <Fragment key={agent.id}>
                <tr className="border-t hover:bg-slate-50">
                  <td className="px-5 py-3">
                    <div className="font-medium">{agent.name}</div>
                    <div className="text-xs text-slate-400">{agent.id}</div>
                  </td>
                  <td className="px-5 py-3 text-slate-600">{agent.adapter_type}</td>
                  <td className="px-5 py-3 text-slate-500">
                    {agent.created_at
                      ? new Date(agent.created_at).toLocaleDateString()
                      : "—"}
                  </td>
                  <td className="px-5 py-3">
                    <button
                      onClick={() => void toggleVersions(agent.id)}
                      className="text-brand-600 hover:underline text-sm"
                    >
                      {expanded === agent.id ? "收起版本" : "管理版本"}
                    </button>
                  </td>
                </tr>
                {expanded === agent.id && (
                  <tr className="border-t bg-slate-50">
                    <td colSpan={4} className="px-8 py-4">
                      <div className="space-y-2 mb-3">
                        {(versions[agent.id] ?? []).length === 0 ? (
                          <div className="text-sm text-slate-400">暂无版本</div>
                        ) : (
                          (versions[agent.id] ?? []).map((v) => (
                            <div
                              key={v.id}
                              className="flex items-center gap-3 text-sm bg-white border rounded-lg px-3 py-2"
                            >
                              <span className="font-medium">{v.version_tag}</span>
                              <span className="text-xs text-slate-400">{v.id}</span>
                            </div>
                          ))
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        <input
                          value={versionTag[agent.id] ?? ""}
                          onChange={(e) =>
                            setVersionTag((prev) => ({
                              ...prev,
                              [agent.id]: e.target.value,
                            }))
                          }
                          placeholder="新版本标签，如 v2-retry"
                          className="border rounded-lg px-3 py-1.5 text-sm w-64"
                        />
                        <button
                          onClick={() => void submitVersion(agent.id)}
                          className="px-3 py-1.5 border rounded-lg text-sm hover:bg-white"
                        >
                          添加版本
                        </button>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </main>
  );
}

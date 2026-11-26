"use client";

import { useCallback, useEffect, useState } from "react";

import {
  TestSuiteDetail,
  TestSuiteInfo,
  createCase,
  createSuite,
  getSuite,
  listSuites,
} from "../../lib/api";

export default function SuitesPage() {
  const [suites, setSuites] = useState<TestSuiteInfo[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<TestSuiteDetail | null>(null);
  const [suiteName, setSuiteName] = useState("");
  const [caseTitle, setCaseTitle] = useState("");
  const [caseQuery, setCaseQuery] = useState("");
  const [caseTools, setCaseTools] = useState("search_pois");
  const [minSteps, setMinSteps] = useState(3);
  const [maxSteps, setMaxSteps] = useState(3);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setSuites(await listSuites());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const openSuite = async (suiteId: string) => {
    setSelected(suiteId);
    setError(null);
    try {
      setDetail(await getSuite(suiteId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const submitSuite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!suiteName.trim()) return;
    setError(null);
    setNotice(null);
    try {
      const created = await createSuite({ name: suiteName.trim() });
      setNotice(`已创建测试集：${created.name}`);
      setSuiteName("");
      await load();
      await openSuite(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const submitCase = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selected || !caseTitle.trim()) return;
    setError(null);
    setNotice(null);
    try {
      await createCase(selected, {
        title: caseTitle.trim(),
        input: { query: caseQuery },
        expected: {
          expected_tools: caseTools
            .split(",")
            .map((t) => t.trim())
            .filter(Boolean),
          min_steps: minSteps,
          max_steps: maxSteps,
        },
      });
      setNotice(`已添加用例：${caseTitle.trim()}`);
      setCaseTitle("");
      setCaseQuery("");
      setDetail(await getSuite(selected));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <main className="max-w-6xl mx-auto px-6 py-10">
      <div className="mb-6">
        <h1 className="text-2xl font-bold">Test Suites</h1>
        <p className="text-slate-500 text-sm">
          管理测试集、测试用例与确定性断言（预期工具轨迹、步数范围）。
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

      <div className="grid md:grid-cols-3 gap-6 items-start">
        <section className="md:col-span-1 space-y-4">
          <form
            onSubmit={submitSuite}
            className="bg-white border rounded-xl p-4 flex gap-2"
          >
            <input
              value={suiteName}
              onChange={(e) => setSuiteName(e.target.value)}
              placeholder="新测试集名称"
              className="flex-1 border rounded-lg px-3 py-2 text-sm min-w-0"
            />
            <button
              type="submit"
              className="px-3 py-2 bg-brand-600 text-white rounded-lg text-sm hover:bg-brand-700 whitespace-nowrap"
            >
              创建
            </button>
          </form>

          <div className="bg-white border rounded-xl divide-y">
            {suites.length === 0 && (
              <div className="p-6 text-center text-slate-400 text-sm">
                暂无测试集
              </div>
            )}
            {suites.map((suite) => (
              <button
                key={suite.id}
                onClick={() => void openSuite(suite.id)}
                className={`w-full text-left px-4 py-3 hover:bg-slate-50 ${
                  selected === suite.id ? "bg-brand-50" : ""
                }`}
              >
                <div className="font-medium text-sm">{suite.name}</div>
                <div className="text-xs text-slate-400 mt-0.5">{suite.id}</div>
              </button>
            ))}
          </div>
        </section>

        <section className="md:col-span-2 space-y-4">
          {!detail && (
            <div className="bg-white border rounded-xl p-12 text-center text-slate-400 text-sm">
              选择左侧测试集查看用例，或创建新测试集。
            </div>
          )}

          {detail && (
            <>
              <div className="bg-white border rounded-xl overflow-hidden">
                <div className="px-5 py-4 border-b">
                  <h2 className="font-semibold">{detail.name}</h2>
                  <p className="text-xs text-slate-500 mt-1">
                    {detail.cases.length} 个用例
                  </p>
                </div>
                <table className="w-full text-sm">
                  <thead className="bg-slate-50 text-slate-500 text-left">
                    <tr>
                      <th className="px-5 py-2.5 font-medium">用例</th>
                      <th className="px-5 py-2.5 font-medium">输入 query</th>
                      <th className="px-5 py-2.5 font-medium">预期工具</th>
                      <th className="px-5 py-2.5 font-medium">步数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.cases.length === 0 && (
                      <tr>
                        <td colSpan={4} className="px-5 py-6 text-center text-slate-400">
                          暂无用例，在下方添加。
                        </td>
                      </tr>
                    )}
                    {detail.cases.map((c) => (
                      <tr key={c.id} className="border-t">
                        <td className="px-5 py-2.5 font-medium">{c.title}</td>
                        <td className="px-5 py-2.5 text-slate-600">
                          {String(c.input?.query ?? "—")}
                        </td>
                        <td className="px-5 py-2.5 text-slate-600">
                          {Array.isArray(c.expected?.expected_tools)
                            ? (c.expected.expected_tools as string[]).join(", ")
                            : "—"}
                        </td>
                        <td className="px-5 py-2.5 text-slate-500">
                          {String(c.expected?.min_steps ?? "?")}–
                          {String(c.expected?.max_steps ?? "?")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <form
                onSubmit={submitCase}
                className="bg-white border rounded-xl p-5 space-y-3"
              >
                <h3 className="font-medium text-sm">添加用例</h3>
                <div className="grid md:grid-cols-2 gap-3">
                  <input
                    value={caseTitle}
                    onChange={(e) => setCaseTitle(e.target.value)}
                    placeholder="用例标题，如 美食搜索-工具超时"
                    className="border rounded-lg px-3 py-2 text-sm"
                  />
                  <input
                    value={caseQuery}
                    onChange={(e) => setCaseQuery(e.target.value)}
                    placeholder="输入 query，如 hangzhou"
                    className="border rounded-lg px-3 py-2 text-sm"
                  />
                  <input
                    value={caseTools}
                    onChange={(e) => setCaseTools(e.target.value)}
                    placeholder="预期工具（逗号分隔）"
                    className="border rounded-lg px-3 py-2 text-sm"
                  />
                  <div className="flex items-center gap-2">
                    <label className="text-xs text-slate-500 whitespace-nowrap">
                      步数范围
                    </label>
                    <input
                      type="number"
                      value={minSteps}
                      onChange={(e) => setMinSteps(Number(e.target.value))}
                      className="border rounded-lg px-3 py-2 text-sm w-20"
                    />
                    <span className="text-slate-400">–</span>
                    <input
                      type="number"
                      value={maxSteps}
                      onChange={(e) => setMaxSteps(Number(e.target.value))}
                      className="border rounded-lg px-3 py-2 text-sm w-20"
                    />
                  </div>
                </div>
                <button
                  type="submit"
                  className="px-4 py-2 bg-brand-600 text-white rounded-lg text-sm hover:bg-brand-700"
                >
                  添加用例
                </button>
              </form>
            </>
          )}
        </section>
      </div>
    </main>
  );
}

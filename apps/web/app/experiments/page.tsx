"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ExperimentSummary, listExperiments } from "../../lib/api";

const STATUS_STYLES: Record<string, string> = {
  draft: "bg-slate-100 text-slate-600",
  queued: "bg-amber-100 text-amber-700",
  running: "bg-sky-100 text-sky-700",
  evaluating: "bg-indigo-100 text-indigo-700",
  completed: "bg-emerald-100 text-emerald-700",
  failed: "bg-red-100 text-red-700",
  cancelled: "bg-slate-200 text-slate-700",
};

const STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  queued: "排队中",
  running: "运行中",
  evaluating: "评估中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

function StatusBadge({ status }: { status: string }) {
  return (
    <span
      className={`px-2 py-0.5 rounded-full text-xs font-medium ${
        STATUS_STYLES[status] ?? "bg-slate-100 text-slate-600"
      }`}
    >
      {STATUS_LABELS[status] ?? status}
    </span>
  );
}

export default function ExperimentsPage() {
  const [items, setItems] = useState<ExperimentSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setItems(await listExperiments());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <main className="max-w-6xl mx-auto px-6 py-10">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold">实验</h1>
          <p className="text-slate-500 text-sm">
            故障注入实验列表。点击实验查看实时进度与运行明细。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => void load()}
            className="px-4 py-2 border rounded-lg hover:bg-white text-sm font-medium"
          >
            刷新
          </button>
          <Link
            href="/experiments/new"
            className="px-4 py-2 bg-brand-600 text-white rounded-lg text-sm font-medium hover:bg-brand-700"
          >
            + 创建实验
          </Link>
        </div>
      </div>

      {loading && (
        <div className="bg-white border rounded-xl p-8 text-center text-slate-500">
          加载中…
        </div>
      )}

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-700 rounded-xl p-4 text-sm">
          无法连接 API：{error}
        </div>
      )}

      {!loading && !error && items.length === 0 && (
        <div className="bg-white border rounded-xl p-12 text-center text-slate-500">
          暂无实验。点击“创建实验”开始。
        </div>
      )}

      {!loading && !error && items.length > 0 && (
        <div className="bg-white border rounded-xl overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-slate-500 text-left">
              <tr>
                <th className="px-5 py-3 font-medium">名称</th>
                <th className="px-5 py-3 font-medium">状态</th>
                <th className="px-5 py-3 font-medium">重复次数</th>
                <th className="px-5 py-3 font-medium">启用缓解</th>
                <th className="px-5 py-3 font-medium">创建时间</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id} className="border-t hover:bg-slate-50">
                  <td className="px-5 py-3">
                    <Link
                      href={`/experiments/${item.id}`}
                      className="text-brand-600 hover:underline font-medium"
                    >
                      {item.name}
                    </Link>
                    <div className="text-xs text-slate-400 mt-0.5">
                      {item.id}
                    </div>
                  </td>
                  <td className="px-5 py-3">
                    <StatusBadge status={item.status} />
                  </td>
                  <td className="px-5 py-3 text-slate-600">
                    {item.repeat_count}
                  </td>
                  <td className="px-5 py-3 text-slate-600">
                    {item.enable_mitigation ? "是" : "否"}
                  </td>
                  <td className="px-5 py-3 text-slate-500">
                    {item.created_at
                      ? new Date(item.created_at).toLocaleString()
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}

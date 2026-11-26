"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  API_BASE,
  ProgressSnapshot,
  cancelExperiment,
  getExperimentProgress,
  submitExperiment,
} from "../../../lib/api";

const STATUS_STYLES: Record<string, string> = {
  pending: "bg-slate-100 text-slate-600",
  running: "bg-sky-100 text-sky-700",
  completed: "bg-emerald-100 text-emerald-700",
  failed: "bg-red-100 text-red-700",
  cancelled: "bg-slate-200 text-slate-700",
  timeout: "bg-amber-100 text-amber-700",
};

const STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  queued: "排队中",
  pending: "待运行",
  running: "运行中",
  evaluating: "评估中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  timeout: "超时",
};

const RUN_KIND_LABELS: Record<string, string> = {
  clean: "无故障",
  faulted: "故障",
  mitigated: "恢复",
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

export default function ExperimentDetailPage() {
  const params = useParams<{ id: string }>();
  const experimentId = Array.isArray(params.id) ? params.id[0] : params.id;

  const [snapshot, setSnapshot] = useState<ProgressSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  const pollingRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const applySnapshot = useCallback((next: ProgressSnapshot) => {
    setSnapshot(next);
    setError(null);
  }, []);

  // 首屏快照 + SSE 订阅；EventSource 断线后降级为 2s 轮询
  useEffect(() => {
    if (!experimentId) return;
    let cancelled = false;
    let source: EventSource | null = null;

    const stopPolling = () => {
      if (pollingRef.current) {
        clearInterval(pollingRef.current);
        pollingRef.current = null;
      }
    };

    const startPolling = () => {
      if (pollingRef.current || cancelled) return;
      setLive(false);
      pollingRef.current = setInterval(() => {
        void getExperimentProgress(experimentId)
          .then(applySnapshot)
          .catch((e: unknown) =>
            setError(e instanceof Error ? e.message : String(e))
          );
      }, 2000);
    };

    void getExperimentProgress(experimentId)
      .then(applySnapshot)
      .catch((e: unknown) =>
        setError(e instanceof Error ? e.message : String(e))
      );

    try {
      source = new EventSource(
        `${API_BASE}/experiments/${experimentId}/progress/stream`
      );
      source.addEventListener("progress", (event) => {
        try {
          applySnapshot(JSON.parse((event as MessageEvent).data));
          setLive(true);
        } catch {
          // 忽略半帧数据，下一次推送会覆盖
        }
      });
      source.addEventListener("done", (event) => {
        try {
          applySnapshot(JSON.parse((event as MessageEvent).data));
        } catch {
          // ignore
        }
        setLive(false);
        source?.close();
      });
      source.onerror = () => {
        source?.close();
        startPolling();
      };
    } catch {
      startPolling();
    }

    return () => {
      cancelled = true;
      source?.close();
      stopPolling();
    };
  }, [experimentId, applySnapshot]);

  const submit = async () => {
    if (!experimentId) return;
    setNotice(null);
    setError(null);
    try {
      const result = await submitExperiment(experimentId);
      setNotice(
        `实验已提交（${STATUS_LABELS[result.status] ?? result.status}），等待执行器处理…`
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const cancel = async () => {
    if (!experimentId) return;
    setNotice(null);
    setError(null);
    try {
      await cancelExperiment(experimentId);
      setNotice("已请求取消，执行器将在当前运行结束后停止。");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const counts = snapshot?.status_counts ?? {};
  const submittable =
    snapshot && ["draft", "queued"].includes(snapshot.status) && !snapshot.terminal;
  const cancellable =
    snapshot && ["draft", "queued", "running"].includes(snapshot.status);

  return (
    <main className="max-w-6xl mx-auto px-6 py-10">
      <div className="mb-6">
        <Link href="/experiments" className="text-sm text-brand-600 hover:underline">
          ← 返回实验列表
        </Link>
        <div className="mt-3 flex items-start justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold">
              {snapshot?.name ?? "实验详情"}
            </h1>
            <p className="text-xs text-slate-400 mt-1">{experimentId}</p>
          </div>
          <div className="flex items-center gap-3">
            <span
              className={`text-xs px-2 py-1 rounded-full ${
                live
                  ? "bg-emerald-100 text-emerald-700"
                  : "bg-slate-100 text-slate-500"
              }`}
            >
              {live ? "实时推送" : "轮询 / 已结束"}
            </span>
            <button
              onClick={() => void submit()}
              disabled={!submittable}
              className="px-4 py-2 bg-brand-600 text-white rounded-lg text-sm font-medium hover:bg-brand-700 disabled:bg-slate-300 disabled:cursor-not-allowed"
            >
              提交执行
            </button>
            <button
              onClick={() => void cancel()}
              disabled={!cancellable}
              className="px-4 py-2 border border-red-300 text-red-600 rounded-lg text-sm font-medium hover:bg-red-50 disabled:border-slate-200 disabled:text-slate-300 disabled:cursor-not-allowed"
            >
              取消实验
            </button>
          </div>
        </div>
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

      {snapshot && (
        <>
          <section className="bg-white border rounded-xl p-6 mb-6">
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-3">
                <StatusBadge status={snapshot.status} />
                <span className="text-sm text-slate-500">
                  {snapshot.finished_runs} / {snapshot.total_runs} 次运行
                </span>
              </div>
              <span className="text-sm font-medium text-slate-700">
                {snapshot.percent}%
              </span>
            </div>
            <div className="h-2.5 bg-slate-100 rounded-full overflow-hidden">
              <div
                className="h-full bg-brand-600 transition-all duration-300"
                style={{ width: `${Math.min(100, snapshot.percent)}%` }}
              />
            </div>
            <div className="mt-5 grid grid-cols-2 md:grid-cols-5 gap-3">
              {[
                ["pending", counts.pending ?? 0],
                ["running", counts.running ?? 0],
                ["completed", counts.completed ?? 0],
                ["failed", counts.failed ?? 0],
                ["cancelled", counts.cancelled ?? 0],
              ].map(([label, value]) => (
                <div key={String(label)} className="bg-slate-50 rounded-lg p-3">
                  <div className="text-xs text-slate-500">
                    {STATUS_LABELS[String(label)] ?? label}
                  </div>
                  <div className="text-xl font-semibold mt-1">{value}</div>
                </div>
              ))}
            </div>
          </section>

          <section className="bg-white border rounded-xl overflow-hidden">
            <div className="px-5 py-4 border-b">
              <h2 className="font-semibold">运行明细</h2>
              <p className="text-xs text-slate-500 mt-1">
                无故障 → 故障 → 恢复，按运行类型与轮次排列。
              </p>
            </div>
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-slate-500 text-left">
                <tr>
                  <th className="px-5 py-3 font-medium">运行 ID</th>
                  <th className="px-5 py-3 font-medium">用例 ID</th>
                  <th className="px-5 py-3 font-medium">类型</th>
                  <th className="px-5 py-3 font-medium">轮次</th>
                  <th className="px-5 py-3 font-medium">状态</th>
                  <th className="px-5 py-3 font-medium">耗时</th>
                </tr>
              </thead>
              <tbody>
                {snapshot.runs.map((run) => (
                  <tr key={run.id} className="border-t">
                    <td className="px-5 py-3 text-xs text-slate-400">
                      {run.id}
                    </td>
                    <td className="px-5 py-3 text-xs text-slate-500">
                      {run.case_id}
                    </td>
                    <td className="px-5 py-3">
                      {RUN_KIND_LABELS[run.run_kind] ?? run.run_kind}
                    </td>
                    <td className="px-5 py-3">{run.trial_no}</td>
                    <td className="px-5 py-3">
                      <StatusBadge status={run.status} />
                      {run.error_message && (
                        <div className="text-xs text-red-500 mt-1 max-w-xs truncate">
                          {run.error_message}
                        </div>
                      )}
                    </td>
                    <td className="px-5 py-3 text-slate-500">
                      {run.duration_ms != null ? `${run.duration_ms} 毫秒` : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </>
      )}
    </main>
  );
}

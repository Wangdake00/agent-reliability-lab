// Shared client-side API helpers for the web console.
export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api/v1";

export interface ApiEnvelope<T> {
  code: number;
  message: string;
  data: T;
}

export interface ExperimentSummary {
  id: string;
  name: string;
  status: string;
  agent_id: string;
  agent_version_id: string;
  suite_id: string;
  fault_plan_id?: string | null;
  repeat_count: number;
  enable_mitigation: boolean;
  created_at?: string;
  metadata?: Record<string, unknown>;
}

export interface RunProgress {
  id: string;
  case_id: string;
  run_kind: string;
  trial_no: number;
  status: string;
  duration_ms?: number | null;
  started_at?: string | null;
  finished_at?: string | null;
  error_message?: string | null;
}

export interface ProgressSnapshot {
  experiment_id: string;
  name: string;
  status: string;
  terminal: boolean;
  total_runs: number;
  finished_runs: number;
  percent: number;
  status_counts: Record<string, number>;
  runs: RunProgress[];
}

export async function agentlabFetch<T = unknown>(
  path: string,
  init?: RequestInit
): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    throw new Error(`AgentLab API ${res.status}: ${await res.text()}`);
  }
  return res.json() as Promise<T>;
}

export async function listExperiments(): Promise<ExperimentSummary[]> {
  const res = await agentlabFetch<ApiEnvelope<ExperimentSummary[]>>(
    "/experiments"
  );
  return res.data ?? [];
}

export async function getExperimentProgress(
  experimentId: string
): Promise<ProgressSnapshot> {
  const res = await agentlabFetch<ApiEnvelope<ProgressSnapshot>>(
    `/experiments/${experimentId}/progress`
  );
  return res.data;
}

export async function submitExperiment(
  experimentId: string
): Promise<{ status: string; progress_url: string }> {
  const res = await agentlabFetch<
    ApiEnvelope<{ status: string; progress_url: string }>
  >(`/experiments/${experimentId}/submit?background=true`, { method: "POST" });
  return res.data;
}

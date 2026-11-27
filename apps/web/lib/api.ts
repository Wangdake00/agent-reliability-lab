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
  error_message?: string | null;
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
    throw new Error(`AgentLab 接口请求失败（${res.status}）：${await res.text()}`);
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

export async function cancelExperiment(
  experimentId: string
): Promise<{ status: string }> {
  const res = await agentlabFetch<ApiEnvelope<{ status: string }>>(
    `/experiments/${experimentId}/cancel`,
    { method: "POST" }
  );
  return res.data;
}

// ---------------------------------------------------------------------------
// Agents
// ---------------------------------------------------------------------------

export interface AgentInfo {
  id: string;
  name: string;
  adapter_type: string;
  description?: string | null;
  created_at?: string;
}

export interface AgentVersionInfo {
  id: string;
  agent_id: string;
  version_tag: string;
  git_commit?: string | null;
  graph_config?: Record<string, unknown>;
  created_at?: string;
}

export async function listAgents(): Promise<AgentInfo[]> {
  const res = await agentlabFetch<ApiEnvelope<AgentInfo[]>>("/agents");
  return res.data ?? [];
}

export async function createAgent(payload: {
  name: string;
  adapter_type?: string;
  description?: string;
}): Promise<AgentInfo> {
  const res = await agentlabFetch<ApiEnvelope<AgentInfo>>("/agents", {
    method: "POST",
    body: JSON.stringify({ adapter_type: "langgraph", ...payload }),
  });
  return res.data;
}

export async function listAgentVersions(
  agentId: string
): Promise<AgentVersionInfo[]> {
  const res = await agentlabFetch<ApiEnvelope<AgentVersionInfo[]>>(
    `/agents/${agentId}/versions`
  );
  return res.data ?? [];
}

export async function createAgentVersion(
  agentId: string,
  payload: { version_tag: string; graph_config?: Record<string, unknown> }
): Promise<AgentVersionInfo> {
  const res = await agentlabFetch<ApiEnvelope<AgentVersionInfo>>(
    `/agents/${agentId}/versions`,
    { method: "POST", body: JSON.stringify({ graph_config: {}, ...payload }) }
  );
  return res.data;
}

// ---------------------------------------------------------------------------
// Test suites & cases
// ---------------------------------------------------------------------------

export interface TestSuiteInfo {
  id: string;
  name: string;
  version_tag?: string;
  description?: string | null;
  tags?: string[];
  created_at?: string;
}

export interface TestCaseInfo {
  id: string;
  suite_id: string;
  title: string;
  input: Record<string, unknown>;
  expected: Record<string, unknown>;
  created_at?: string;
}

export interface TestSuiteDetail extends TestSuiteInfo {
  cases: TestCaseInfo[];
}

export async function listSuites(): Promise<TestSuiteInfo[]> {
  const res = await agentlabFetch<ApiEnvelope<TestSuiteInfo[]>>("/suites");
  return res.data ?? [];
}

export async function createSuite(payload: {
  name: string;
  description?: string;
}): Promise<TestSuiteInfo> {
  const res = await agentlabFetch<ApiEnvelope<TestSuiteInfo>>("/suites", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return res.data;
}

export async function getSuite(suiteId: string): Promise<TestSuiteDetail> {
  const res = await agentlabFetch<ApiEnvelope<TestSuiteDetail>>(
    `/suites/${suiteId}`
  );
  return res.data;
}

export async function createCase(
  suiteId: string,
  payload: {
    title: string;
    input: Record<string, unknown>;
    expected: Record<string, unknown>;
  }
): Promise<TestCaseInfo> {
  const res = await agentlabFetch<ApiEnvelope<TestCaseInfo>>(
    `/suites/${suiteId}/cases`,
    { method: "POST", body: JSON.stringify(payload) }
  );
  return res.data;
}

// ---------------------------------------------------------------------------
// Fault plans
// ---------------------------------------------------------------------------

export interface FaultPlanInfo {
  id: string;
  name: string;
  version: number;
  faults: Array<Record<string, unknown>>;
  created_at?: string;
}

export async function listFaultPlans(): Promise<FaultPlanInfo[]> {
  const res = await agentlabFetch<ApiEnvelope<FaultPlanInfo[]>>(
    "/experiments/fault-plans"
  );
  return res.data ?? [];
}

// ---------------------------------------------------------------------------
// Experiment creation & reports
// ---------------------------------------------------------------------------

export interface ExperimentCreatePayload {
  name: string;
  agent_id: string;
  agent_version_id: string;
  suite_id: string;
  fault_plan_id?: string | null;
  repeat_count?: number;
  enable_mitigation?: boolean;
  timeout_seconds?: number;
  description?: string;
  budget?: Record<string, unknown>;
}

export async function createExperiment(
  payload: ExperimentCreatePayload
): Promise<ExperimentSummary> {
  const res = await agentlabFetch<ApiEnvelope<ExperimentSummary>>(
    "/experiments",
    { method: "POST", body: JSON.stringify(payload) }
  );
  return res.data;
}

export interface RunScoreDetail {
  metric: string;
  passed: boolean;
  score?: number | null;
  reason?: string | null;
  judge?: string;
}

export interface ExperimentRunDetail {
  id: string;
  case_id: string;
  run_kind: string;
  status: string;
  duration_ms?: number | null;
  trajectory_summary?: Record<string, unknown>;
  fault_injection?: Record<string, unknown>;
  scores: RunScoreDetail[];
}

export interface ExperimentReport {
  experiment: ExperimentSummary;
  total_runs: number;
  status_breakdown: Record<string, number>;
  metrics: Record<string, number>;
  flaky_cases: string[];
  per_case: Array<Record<string, unknown>>;
  scoring: Record<string, number>;
  runs: ExperimentRunDetail[];
}

export async function getExperimentReport(
  experimentId: string
): Promise<ExperimentReport> {
  const res = await agentlabFetch<ApiEnvelope<ExperimentReport>>(
    `/reports/experiment/${experimentId}`
  );
  return res.data;
}

export interface BaselineInfo {
  id: string;
  name?: string;
  experiment_id?: string;
  metrics?: Record<string, number>;
  created_at?: string;
}

export async function captureBaseline(
  experimentId: string
): Promise<BaselineInfo> {
  const res = await agentlabFetch<ApiEnvelope<BaselineInfo>>(
    "/reports/baselines",
    { method: "POST", body: JSON.stringify({ experiment_id: experimentId }) }
  );
  return res.data;
}

export interface RegressionReport {
  id: string;
  overall_status: string;
  gate_passed: boolean;
  gate_failures: string[];
  pass_rate_delta?: number;
  recovery_rate_delta?: number;
  created_at?: string;
}

export async function compareRegression(
  baselineId: string,
  candidateExperimentId: string
): Promise<RegressionReport> {
  const res = await agentlabFetch<ApiEnvelope<RegressionReport>>(
    "/reports/compare",
    {
      method: "POST",
      body: JSON.stringify({
        baseline_id: baselineId,
        candidate_experiment_id: candidateExperimentId,
      }),
    }
  );
  return res.data;
}

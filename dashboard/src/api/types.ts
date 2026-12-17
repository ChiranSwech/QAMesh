export type EventStatus = "passed" | "failed" | "skipped" | "error" | "warn";
export type RunStatus = "running" | "passed" | "failed" | "error" | "interrupted";
export type LayerType =
  | "core"
  | "web"
  | "mobile"
  | "api"
  | "accessibility"
  | "performance"
  | "ai_eval"
  | "exploratory";

export type EvidenceKind =
  | "screenshot"
  | "trace"
  | "log"
  | "network"
  | "accessibility_tree"
  | "report"
  | "artifact";

export interface EvidenceRef {
  evidence_id: string;
  kind: EvidenceKind;
  path: string;
  media_type: string;
  sha256: string | null;
  description: string | null;
  metadata: Record<string, unknown>;
}

export interface ExecutionError {
  error_type: string;
  message: string;
  stack_trace: string | null;
  details: Record<string, unknown>;
}

export interface EventSchemaV1 {
  schema_version: string;
  event_id: string;
  run_id: string;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  engine_name: string;
  layer: LayerType;
  suite_name: string;
  test_case: string;
  status: EventStatus;
  started_at: string;
  ended_at: string;
  duration_ms: number | null;
  environment: string;
  device_info: Record<string, unknown>;
  metrics: Record<string, number>;
  evidence: EvidenceRef[];
  error: ExecutionError | null;
  error_fingerprint: string | null;
  tags: string[];
  metadata: Record<string, unknown>;
}

export interface RunRecord {
  schema_version: string;
  run_id: string;
  project_name: string;
  environment: string;
  engines: string[];
  status: RunStatus;
  trace_id: string;
  started_at: string;
  ended_at: string | null;
  duration_ms: number | null;
  total_events: number;
  passed_events: number;
  failed_events: number;
  skipped_events: number;
  error_events: number;
  metadata: Record<string, unknown>;
}

export interface LayerSummary {
  layer: LayerType;
  total: number;
  passed: number;
  failed: number;
  skipped: number;
  error: number;
  warn: number;
  duration_ms: number;
}

export interface FailureCluster {
  fingerprint: string;
  error_type: string;
  message: string;
  count: number;
  engines: string[];
  layers: LayerType[];
  test_cases: string[];
  evidence_paths: string[];
}

export interface TraceSpanSummary {
  event_id: string;
  run_id: string;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  engine_name: string;
  layer: LayerType;
  suite_name: string;
  test_case: string;
  status: EventStatus;
  duration_ms: number;
  traceparent: string;
  evidence: EvidenceRef[];
  error_fingerprint: string | null;
  correlated_traceparents: string[];
}

export interface RunReport {
  schema_version: string;
  run: RunRecord;
  layers: LayerSummary[];
  failure_clusters: FailureCluster[];
  spans: TraceSpanSummary[];
  evidence_count: number;
  evidence_by_kind: Record<string, number>;
}

export interface RunTrendPoint {
  run_id: string;
  status: RunStatus;
  started_at: string;
  duration_ms: number;
  total_events: number;
  passed_events: number;
  failed_events: number;
  error_events: number;
  pass_rate: number;
}

export interface TopFailureFingerprint {
  fingerprint: string;
  error_type: string;
  message: string;
  count: number;
  engines: string[];
  test_cases: string[];
}

export interface QualityTrends {
  window_size: number;
  total_runs: number;
  overall_pass_rate: number;
  average_duration_ms: number;
  recent_runs: RunTrendPoint[];
  layer_pass_rates: Record<string, number>;
  top_failure_fingerprints: TopFailureFingerprint[];
}

export interface EngineMetadata {
  name: string;
  version: string;
  layer: LayerType;
  description: string;
  capabilities: string[];
}

export interface FlakyTestInsight {
  test_key: string;
  engine_name: string;
  layer: LayerType;
  suite_name: string;
  test_case: string;
  total_executions: number;
  passed_count: number;
  failed_count: number;
  error_count: number;
  transitions: number;
  flake_rate: number;
  classification: "stable" | "flaky" | "consistently_failing";
  last_status: EventStatus;
  last_run_id: string;
  history?: string[];
}

export interface FlakinessReport {
  runs_analyzed: number;
  total_unique_tests: number;
  flaky_tests: number;
  consistently_failing_tests: number;
  stable_tests: number;
  insights: FlakyTestInsight[];
}

export interface DashboardOverview {
  qamesh_version: string;
  project_name: string;
  environment: string;
  config: Record<string, unknown>;
  engines: EngineMetadata[];
  runs: RunRecord[];
  trends: QualityTrends;
  flakiness?: FlakinessReport;
  static_mode?: boolean;
}

export interface EvidenceExcerpt {
  evidence_id: string;
  kind: EvidenceKind;
  path: string;
  media_type: string;
  exists: boolean;
  size_bytes: number | null;
  sha256: string | null;
  integrity_verified?: boolean | null;
  excerpt: string | null;
}

export interface HttpExchangeItem {
  method: string;
  url: string;
  status_code?: number;
  elapsed_ms?: number;
  request_headers?: Record<string, string>;
  response_headers?: Record<string, string>;
  request_body?: unknown;
  response_body?: unknown;
  request_traceparent?: string;
  response_traceparent?: string;
  failure?: unknown;
  resource_type?: string;
}

export interface EvalMetricItem {
  metric_name: string;
  score: number;
  threshold?: number | null;
  passed: boolean;
  reason?: string | null;
}

export interface EvalRecordItem {
  framework: string;
  case_name: string;
  overall_score: number;
  passed: boolean;
  evaluation_mode?: string;
  metrics?: EvalMetricItem[];
  prompt?: string | null;
  actual_output?: string | null;
  expected_output?: string | null;
  latency_ms?: number | null;
  cost_usd?: number | null;
  model_name?: string | null;
}

export interface HealingProposalItem {
  proposal_id?: string;
  target_step_index?: number;
  target_test?: string;
  original_selector: string;
  proposed_selector: string;
  confidence?: number;
  strategy?: string;
  rationale?: string;
  status?: string;
  patch_diff?: string;
}

export interface ExplorationTracePayload {
  exploration_id?: string;
  target_url?: string;
  persona?: string;
  visited_urls?: string[];
  steps?: unknown[];
  visual_issue_count?: number;
  summary?: Record<string, unknown>;
}

export interface ScreenshotGalleryItem {
  evidenceId: string;
  url: string;
  title: string;
  sha256: string | null;
  integrityVerified: boolean | null;
}

export interface RunDetailPayload {
  report: RunReport;
  events: EventSchemaV1[];
  evidence_excerpts: Record<string, EvidenceExcerpt>;
  evidence_urls: Record<string, string>;
}

export interface CorrelatedEvidence {
  trace_id: string;
  run_ids: string[];
  layers_present: LayerType[];
  spans: TraceSpanSummary[];
  traceparent_links: Array<{
    event_id: string;
    run_id: string;
    layer: LayerType;
    engine: string;
    test_case: string;
    status: EventStatus;
    span_id: string;
    parent_span_id: string | null;
    traceparent: string;
    correlated_traceparents: string[];
  }>;
  evidence_items: EvidenceExcerpt[];
  failure_clusters: FailureCluster[];
}

export interface TraceDetailPayload {
  trace_report: {
    trace_id: string;
    runs: RunRecord[];
    total_events: number;
    layers: LayerSummary[];
    failure_clusters: FailureCluster[];
    spans: TraceSpanSummary[];
    evidence_count: number;
    evidence_by_kind: Record<string, number>;
  };
  correlated: CorrelatedEvidence;
}

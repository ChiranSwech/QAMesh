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
  test_id?: string | null;
  retry_attempt?: number | null;
  owner?: string | null;
  priority?: string | null;
  module?: string | null;
  feature?: string | null;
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

export type ReadinessStatus = "ready" | "ready_with_warnings" | "not_ready" | "inconclusive";
export type GateStatus = "pass" | "warn" | "fail" | "inconclusive";
export type EvidenceCompletenessStatus = "complete" | "partial" | "missing" | "not_applicable";
export type ClusterSeverity = "blocker" | "high" | "medium";
export type HistoryConfidence = "insufficient" | "low" | "moderate" | "high";

export interface FailureCluster {
  fingerprint: string;
  error_type: string;
  message: string;
  count: number;
  severity?: ClusterSeverity;
  engines: string[];
  layers: LayerType[];
  test_cases: string[];
  evidence_paths: string[];
  is_new?: boolean | null;
  first_seen_run_id?: string | null;
  occurrences_across_runs?: number;
}

export interface EvidenceCompleteness {
  status: EvidenceCompletenessStatus;
  total_events: number;
  events_with_evidence: number;
  failed_events: number;
  failed_events_with_evidence: number;
  failed_events_missing_evidence: number;
  overall_coverage_pct: number;
  failure_coverage_pct: number;
  missing_evidence_tests: string[];
  by_kind: Record<string, number>;
}

export interface ReadinessGate {
  gate_id: string;
  name: string;
  status: GateStatus;
  actual: string;
  threshold: string;
  explanation: string;
}

export interface QualityReadiness {
  status: ReadinessStatus;
  headline: string;
  summary: string;
  executed_events: number;
  executed_pass_rate: number;
  gates: ReadinessGate[];
}

export interface ExecutiveSummary {
  verdict: string;
  readiness_status: ReadinessStatus;
  headline: string;
  executed_events: number;
  skipped_events: number;
  warn_events: number;
  executed_pass_rate: number;
  total_duration_ms: number;
  p95_duration_ms: number;
  active_layers: string[];
  failure_cluster_count: number;
  top_blocker: string | null;
  evidence_status: EvidenceCompletenessStatus;
  takeaways: string[];
}

export interface RegressionSummary {
  baseline_run_id: string;
  new_regressions: string[];
  fixes_verified: string[];
  persisting_failures: string[];
  added_tests: string[];
  removed_tests: string[];
  duration_regressions: Array<Record<string, unknown>>;
  pass_rate_delta: number;
  duration_delta_ms: number;
  summary_text: string;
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

export type ConfidenceLevel = "high" | "medium" | "low";
export type ReliabilityTier = "rock_solid" | "reliable" | "fragile" | "unreliable";
export type RecommendationPriority = "critical" | "high" | "medium" | "low";

export interface RootCauseCorrelation {
  root_cause_key: string;
  correlation_basis: "trace_id" | "error_fingerprint";
  probable_origin_layer: LayerType;
  affected_layers: LayerType[];
  affected_engines: string[];
  affected_tests: string[];
  error_summary: string;
  confidence: ConfidenceLevel;
  explanation: string;
}

export interface RetryAnalytics {
  total_executed: number;
  first_attempt_passed: number;
  passed_on_retry: number;
  failed_all_attempts: number;
  first_pass_yield_pct: number;
  eventual_pass_rate_pct: number;
  retried_tests: string[];
}

export interface QualityRecommendation {
  priority: RecommendationPriority;
  category: string;
  title: string;
  action: string;
  related_items: string[];
}

export interface QualityIntelligenceReport {
  overall_reliability_index: number;
  reliability_tier: ReliabilityTier;
  test_reliability_limit?: number | null;
  test_reliability_truncated?: boolean;
  root_causes: RootCauseCorrelation[];
  retry_analytics: RetryAnalytics;
  recommendations: QualityRecommendation[];
}

export type TrendDirection = "improved" | "regressed" | "unchanged" | "no_baseline";
export type ReleaseDecisionCode = "GO" | "GO_WITH_CONDITIONS" | "NO_GO" | "INCONCLUSIVE";
export type HealthStatus = "healthy" | "watch" | "at_risk" | "insufficient_data";

export interface DomainIntelligenceReport {
  api?: {
    total_calls: number;
    error_rate_pct: number;
    avg_latency_ms: number;
    p95_latency_ms: number;
  } | null;
  performance?: {
    profiles_count?: number;
    p95_profiles_reporting?: number;
    partial_metrics?: boolean;
    avg_ms?: number;
    p95_ms: number;
    p95_delta_ms?: number | null;
    error_rate?: number;
    percentile_aggregation_basis?: "single_profile" | "max_of_profile_summaries" | "none";
    rps_aggregation_basis?: "single_profile" | "unmerged_multiple_profiles" | "none";
    avg_latency_basis?: "single_profile" | "mean_of_profile_avgs" | "none";
    error_rate_basis?: "single_profile" | "max_of_profile_error_rates" | "none";
    rps: number;
    sla_passed: number;
    sla_failed: number;
    regression_detected: boolean;
  } | null;
  accessibility?: {
    total_violations: number;
    critical_count: number;
    serious_count: number;
    geometry_issues: number;
    trend_direction: TrendDirection;
  } | null;
  device_compatibility?: {
    disparity_detected: boolean;
    disparity_note: string;
  } | null;
  ai_eval?: {
    avg_score: number;
    total_cost_usd: number;
    total_tokens: number;
    quality_trend: TrendDirection;
  } | null;
}

export interface DecisionSupportReport {
  requirements_traceability: {
    total_requirements: number;
    linked_count?: number;
    executed_count?: number;
    verified_count: number;
    warning_count?: number;
    failing_count: number;
    skipped_only_count?: number;
    uncovered_count: number;
    linked_coverage_pct?: number;
    verified_coverage_pct?: number;
    coverage_pct: number;
  };
  coverage_gaps: {
    total_gaps: number;
    gaps: Array<{ gap_type: string; severity: string; target: string; explanation: string }>;
  };
  release_decision: {
    decision: ReleaseDecisionCode;
    summary: string;
    blocking_failures: number;
    warnings: number;
    policy_profile?: "strict" | "balanced" | "smoke";
    active_waivers?: number;
    expired_waivers?: number;
    gates?: Array<{
      gate_id: string;
      name: string;
      status: string;
      actual: string;
      target: string;
      blocking: boolean;
      explanation: string;
      waived_count?: number;
      waived_test_ids?: string[];
    }>;
  };
  project_health: {
    score: number;
    status: HealthStatus;
    runs_analyzed: number;
    explanation: string;
  };
  investigation_brief: {
    summary: string;
    citations: Array<{ event_id: string; test_case: string; traceparent: string }>;
  };
}

export interface RunReport {
  schema_version: string;
  run: RunRecord;
  layers: LayerSummary[];
  failure_clusters: FailureCluster[];
  spans: TraceSpanSummary[];
  evidence_count: number;
  evidence_by_kind: Record<string, number>;
  evidence_completeness?: EvidenceCompleteness | null;
  quality_readiness?: QualityReadiness | null;
  executive_summary?: ExecutiveSummary | null;
  regression_summary?: RegressionSummary | null;
  quality_intelligence?: QualityIntelligenceReport | null;
  domain_intelligence?: DomainIntelligenceReport | null;
  decision_support?: DecisionSupportReport | null;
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
  skipped_events?: number;
  warn_events?: number;
  executed_events?: number;
  pass_rate: number;
  executed_pass_rate?: number;
}

export interface TopFailureFingerprint {
  fingerprint: string;
  error_type: string;
  message: string;
  count: number;
  severity?: ClusterSeverity;
  engines: string[];
  test_cases: string[];
}

export interface QualityTrends {
  window_size: number;
  total_runs: number;
  executed_events?: number;
  skipped_events?: number;
  overall_pass_rate: number;
  executed_pass_rate?: number;
  average_duration_ms: number;
  history_confidence?: HistoryConfidence;
  history_note?: string;
  runs_with_failures?: number;
  recent_runs: RunTrendPoint[];
  layer_pass_rates: Record<string, number>;
  layer_executed_pass_rates?: Record<string, number>;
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
  classification:
    | "stable"
    | "flaky"
    | "consistently_failing"
    | "fixed"
    | "regressed"
    | "inconsistent_same_revision"
    | "mixed_revision_history"
    | "insufficient_history";
  last_status: EventStatus;
  last_run_id: string;
  revisions?: string[];
  retry_attempts?: number[];
  provenance_available?: boolean;
  history?: string[];
}

export interface FlakinessReport {
  runs_analyzed: number;
  total_unique_tests: number;
  flaky_tests: number;
  consistently_failing_tests: number;
  stable_tests: number;
  fixed_tests?: number;
  regressed_tests?: number;
  inconsistent_same_revision_tests?: number;
  insufficient_history_tests?: number;
  insights_limit?: number | null;
  insights_truncated?: boolean;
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
  report_scope?: "full" | "aggregate";
  events: EventSchemaV1[];
  evidence_excerpts: Record<string, EvidenceExcerpt>;
  evidence_urls: Record<string, string>;
  event_facets?: {
    tags: string[];
    owners: string[];
    priorities: string[];
    modules: string[];
    features: string[];
    layers: string[];
    engines: string[];
  };
  focus_event_id?: string;
  event_page?: {
    limit: number;
    total_count: number;
    next_cursor: string | null;
    cursor: string | null;
  };
}

export interface RunEventFilters {
  status?: string[];
  tag?: string[];
  owner?: string[];
  priority?: string[];
  module?: string[];
  feature?: string[];
  layer?: string[];
  engine?: string[];
  q?: string;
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

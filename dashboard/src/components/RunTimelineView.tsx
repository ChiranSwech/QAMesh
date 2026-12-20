import { lazy, Suspense, useMemo, useState } from "react";
import { ArrowLeft, GitBranch, Layers, Search } from "lucide-react";
import type { EventSchemaV1, RunDetailPayload, ScreenshotGalleryItem } from "../api/types";
import {
  buildStatusBreakdownOption,
  buildTimelineChartOption,
  computeDurationStats,
  formatDuration,
} from "../utils/chartData";
import { LazyEChartBox as EChartBox } from "./LazyEChartBox";

const DomainInsightsView = lazy(() =>
  import("./DomainInsightsView").then((m) => ({ default: m.DomainInsightsView }))
);

interface RunTimelineViewProps {
  detail: RunDetailPayload;
  selectedEventId: string | null;
  onSelectEvent: (event: EventSchemaV1) => void;
  onSelectTrace: (traceId: string) => void;
  onOpenShot: (shot: ScreenshotGalleryItem) => void;
  onBack: () => void;
}

export function RunTimelineView({
  detail,
  selectedEventId,
  onSelectEvent,
  onSelectTrace,
  onOpenShot,
  onBack,
}: RunTimelineViewProps) {
  const { report, events } = detail;
  const { run } = report;
  const [runTab, setRunTab] = useState<"timeline" | "domains">("timeline");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [layerFilter, setLayerFilter] = useState<string>("all");
  const [query, setQuery] = useState<string>("");

  const filteredEvents = useMemo(() => {
    const q = query.trim().toLowerCase();
    return events.filter((ev) => {
      if (statusFilter === "missing_evidence") {
        const isBad = ev.status === "failed" || ev.status === "error";
        if (!isBad || ev.evidence.length > 0) {
          return false;
        }
      } else if (statusFilter !== "all" && ev.status !== statusFilter) {
        return false;
      }
      if (layerFilter !== "all" && ev.layer !== layerFilter) {
        return false;
      }
      if (
        q &&
        !ev.test_case.toLowerCase().includes(q) &&
        !ev.suite_name.toLowerCase().includes(q) &&
        !ev.engine_name.toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });
  }, [events, statusFilter, layerFilter, query]);

  const execSum = report.executive_summary ?? null;
  const readiness = report.quality_readiness ?? null;
  const evComp = report.evidence_completeness ?? null;
  const regSum = report.regression_summary ?? null;
  const qi = report.quality_intelligence ?? null;
  const di = report.domain_intelligence ?? null;
  const ds = report.decision_support ?? null;
  const readinessBadge =
    readiness?.status === "ready"
      ? "badge-passed"
      : readiness?.status === "ready_with_warnings"
        ? "badge-error"
        : readiness?.status === "inconclusive"
          ? "badge-neutral"
          : "badge-failed";
  const gateBadge = (st: string) =>
    st === "pass"
      ? "badge-passed"
      : st === "fail"
        ? "badge-failed"
        : st === "warn"
          ? "badge-error"
          : "badge-neutral";

  const timelineHeight = Math.max(220, Math.min(480, filteredEvents.length * 36 + 70));
  const durStats = useMemo(() => computeDurationStats(events), [events]);

  return (
    <div className="stack">
      <div className="subbar">
        <button className="ghost-btn" onClick={onBack}>
          <ArrowLeft size={15} /> Back to Trends
        </button>
        <div className="run-meta-strip">
          <div className="pill-row">
            <button
              type="button"
              className={`filter-pill ${runTab === "timeline" ? "active" : ""}`}
              onClick={() => setRunTab("timeline")}
            >
              Timeline &amp; Events
            </button>
            <button
              type="button"
              className={`filter-pill ${runTab === "domains" ? "active" : ""}`}
              onClick={() => setRunTab("domains")}
            >
              <Layers size={13} /> Domain Insights
            </button>
          </div>
          <span className="mono strong">{run.run_id}</span>
          <span className={`badge badge-${run.status}`}>{run.status}</span>
          <span className="muted">Duration: {formatDuration(run.duration_ms)}</span>
          <span className="pill mono">p95: {formatDuration(durStats.p95Ms)}</span>
          <button
            className="ghost-btn mono"
            onClick={() => onSelectTrace(run.trace_id)}
            title="Inspect cross-layer trace correlation"
          >
            <GitBranch size={14} /> trace:{run.trace_id.slice(0, 12)}...
          </button>
        </div>
      </div>

      {runTab === "domains" ? (
        <Suspense fallback={<div className="panel muted">Loading domain insights...</div>}>
          <DomainInsightsView
            detail={detail}
            onSelectEvent={onSelectEvent}
            onOpenShot={onOpenShot}
          />
        </Suspense>
      ) : (
        <>
          {execSum && (
            <section className="panel">
              <div className="panel-header">
                <h3>Executive Summary &amp; Quality Readiness</h3>
                <span className={`badge ${readinessBadge}`}>
                  {execSum.readiness_status.replaceAll("_", " ").toUpperCase()}
                </span>
              </div>
              <div className="subbar" style={{ marginBottom: 6 }}>
                <strong>{execSum.headline}</strong>
                <span className="muted mono">
                  Executed pass rate: {(execSum.executed_pass_rate * 100).toFixed(1)}% (
                  {execSum.executed_events} executed, {execSum.skipped_events} skipped excluded)
                </span>
              </div>
              {execSum.top_blocker && (
                <div className="muted">
                  <strong className="amber">Top Blocker:</strong> {execSum.top_blocker}
                </div>
              )}
            </section>
          )}

          {readiness && readiness.gates.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3>Quality Readiness Gates</h3>
                <span className="muted">Explicit pass / warn / fail / inconclusive rules</span>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Gate</th>
                      <th>Status</th>
                      <th>Actual</th>
                      <th>Threshold</th>
                      <th>Explanation</th>
                    </tr>
                  </thead>
                  <tbody>
                    {readiness.gates.map((g) => (
                      <tr key={g.gate_id}>
                        <td>
                          <strong>{g.name}</strong>
                        </td>
                        <td>
                          <span className={`badge ${gateBadge(g.status)}`}>
                            {g.status.toUpperCase()}
                          </span>
                        </td>
                        <td className="mono">{g.actual}</td>
                        <td className="mono muted">{g.threshold}</td>
                        <td>{g.explanation}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {evComp && evComp.failed_events_missing_evidence > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3>Evidence Completeness Gaps</h3>
                <span className="badge badge-error">
                  {evComp.failed_events_missing_evidence} failing test(s) missing artifacts
                </span>
              </div>
              <div className="muted" style={{ marginBottom: 8 }}>
                Overall: <strong>{evComp.overall_coverage_pct}%</strong> (
                {evComp.events_with_evidence}/{evComp.total_events}) · Failures:{" "}
                <strong>{evComp.failure_coverage_pct}%</strong> (
                {evComp.failed_events_with_evidence}/{evComp.failed_events})
              </div>
              <div className="pill-row">
                {evComp.missing_evidence_tests.map((tc) => {
                  const testName = tc.split("::").pop() ?? tc;
                  return (
                    <button
                      key={tc}
                      type="button"
                      className="link-btn mono"
                      onClick={() => {
                        setStatusFilter("missing_evidence");
                        setQuery(testName);
                      }}
                    >
                      {tc}
                    </button>
                  );
                })}
              </div>
            </section>
          )}

          {regSum && (
            <section className="panel">
              <div className="panel-header">
                <h3>Regression Summary vs Previous Run</h3>
                <span className="mono muted">{regSum.baseline_run_id}</span>
              </div>
              <div>
                {regSum.summary_text} · Pass rate delta:{" "}
                <strong className="mono">
                  {regSum.pass_rate_delta >= 0 ? "+" : ""}
                  {(regSum.pass_rate_delta * 100).toFixed(1)}%
                </strong>{" "}
                · Duration delta:{" "}
                <strong className="mono">
                  {regSum.duration_delta_ms >= 0 ? "+" : ""}
                  {formatDuration(regSum.duration_delta_ms)}
                </strong>
              </div>
            </section>
          )}

          {qi && (
            <section className="panel">
              <div className="panel-header">
                <h3>Quality Intelligence</h3>
                <span
                  className={`badge ${
                    qi.reliability_tier === "rock_solid"
                      ? "badge-passed"
                      : qi.reliability_tier === "reliable"
                        ? "badge-neutral"
                        : qi.reliability_tier === "fragile"
                          ? "badge-error"
                          : "badge-failed"
                  }`}
                >
                  Reliability {qi.overall_reliability_index}/100 (
                  {qi.reliability_tier.replaceAll("_", " ")})
                </span>
              </div>
              <div className="muted" style={{ marginBottom: 8 }}>
                First-Pass Yield:{" "}
                <strong className="mono">{qi.retry_analytics.first_pass_yield_pct}%</strong> ·
                Eventual Pass Rate:{" "}
                <strong className="mono">{qi.retry_analytics.eventual_pass_rate_pct}%</strong> ·
                Passed on Retry:{" "}
                <strong className="mono">{qi.retry_analytics.passed_on_retry}</strong>
              </div>
              {qi.root_causes.length > 0 && (
                <div className="table-wrap" style={{ marginBottom: 8 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Root Cause</th>
                        <th>Confidence</th>
                        <th>Origin</th>
                        <th>Affected Layers</th>
                        <th>Explanation</th>
                      </tr>
                    </thead>
                    <tbody>
                      {qi.root_causes.slice(0, 6).map((rc) => (
                        <tr key={rc.root_cause_key}>
                          <td className="mono">{rc.root_cause_key}</td>
                          <td>
                            <span
                              className={`badge ${
                                rc.confidence === "high"
                                  ? "badge-failed"
                                  : rc.confidence === "medium"
                                    ? "badge-error"
                                    : "badge-neutral"
                              }`}
                            >
                              {rc.confidence.toUpperCase()}
                            </span>
                          </td>
                          <td className="mono">{rc.probable_origin_layer}</td>
                          <td className="mono">{rc.affected_layers.join(", ")}</td>
                          <td>{rc.explanation}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {qi.recommendations.length > 0 && (
                <div style={{ display: "grid", gap: 6 }}>
                  {qi.recommendations.map((rec) => (
                    <div key={`${rec.category}-${rec.title}`}>
                      <span
                        className={`badge ${
                          rec.priority === "critical"
                            ? "badge-failed"
                            : rec.priority === "high"
                              ? "badge-error"
                              : "badge-neutral"
                        }`}
                      >
                        {rec.priority.toUpperCase()}
                      </span>{" "}
                      <strong>{rec.title}</strong> —{" "}
                      <span className="muted">{rec.action}</span>
                    </div>
                  ))}
                </div>
              )}
            </section>
          )}

          {di &&
            (di.api ||
              di.performance ||
              di.accessibility ||
              di.device_compatibility ||
              di.ai_eval) && (
              <section className="panel">
                <div className="panel-header">
                  <h3>Domain Intelligence</h3>
                  <span className="muted">Cross-domain comparisons &amp; trends</span>
                </div>
                <div style={{ display: "grid", gap: 8 }}>
                  {di.api && (
                    <div>
                      <strong>API:</strong> {di.api.total_calls} calls · error rate{" "}
                      <span className="mono">{di.api.error_rate_pct}%</span> · avg{" "}
                      <span className="mono">{formatDuration(di.api.avg_latency_ms)}</span> · p95{" "}
                      <span className="mono">{formatDuration(di.api.p95_latency_ms)}</span>
                    </div>
                  )}
                  {di.performance && (() => {
                    const pf = di.performance;
                    const p95Missing =
                      pf.percentile_aggregation_basis === "none" ||
                      ((pf.profiles_count ?? 0) > 0 &&
                        (pf.p95_profiles_reporting ?? 0) < (pf.profiles_count ?? 0));
                    return (
                      <div>
                        <strong>Performance:</strong> avg{" "}
                        <span className="mono">
                          {pf.avg_latency_basis === "none"
                            ? "—"
                            : formatDuration(pf.avg_ms ?? 0)}
                        </span>
                        {pf.avg_latency_basis &&
                          pf.avg_latency_basis !== "single_profile" &&
                          pf.avg_latency_basis !== "none" && (
                            <span className="muted">
                              {" "}
                              ({pf.avg_latency_basis.replaceAll("_", " ")})
                            </span>
                          )}{" "}
                        · p95{" "}
                        <span className="mono">
                          {pf.percentile_aggregation_basis === "none"
                            ? "—"
                            : formatDuration(pf.p95_ms)}
                        </span>
                        {pf.percentile_aggregation_basis &&
                          pf.percentile_aggregation_basis !== "single_profile" &&
                          pf.percentile_aggregation_basis !== "none" && (
                            <span className="muted">
                              {" "}
                              ({pf.percentile_aggregation_basis.replaceAll("_", " ")}
                              {pf.partial_metrics
                                ? ` · partial ${pf.p95_profiles_reporting ?? 0}/${pf.profiles_count ?? 0}`
                                : ""}
                              )
                            </span>
                          )}
                        {pf.p95_delta_ms !== null && pf.p95_delta_ms !== undefined && (
                          <span>
                            {" "}
                            ({pf.p95_delta_ms >= 0 ? "+" : ""}
                            {formatDuration(pf.p95_delta_ms)})
                          </span>
                        )}{" "}
                        · RPS{" "}
                        <span className="mono">
                          {pf.rps_aggregation_basis === "none" ? "—" : pf.rps}
                        </span>
                        {pf.rps_aggregation_basis === "unmerged_multiple_profiles" && (
                          <span className="muted"> (unmerged)</span>
                        )}{" "}
                        · err{" "}
                        <span className="mono">
                          {pf.error_rate_basis === "none"
                            ? "—"
                            : `${((pf.error_rate ?? 0) * 100).toFixed(2)}%`}
                        </span>
                        {pf.error_rate_basis &&
                          pf.error_rate_basis !== "single_profile" &&
                          pf.error_rate_basis !== "none" && (
                            <span className="muted">
                              {" "}
                              ({pf.error_rate_basis.replaceAll("_", " ")})
                            </span>
                          )}{" "}
                        · SLA{" "}
                        <span className="mono">
                          {pf.sla_passed}p/{pf.sla_failed}f
                        </span>{" "}
                        <span
                          className={`badge ${
                            pf.regression_detected
                              ? "badge-failed"
                              : p95Missing
                                ? "badge-neutral"
                                : "badge-passed"
                          }`}
                        >
                          {pf.regression_detected
                            ? "REGRESSION"
                            : p95Missing
                              ? "INCONCLUSIVE"
                              : "CLEAN"}
                        </span>
                      </div>
                    );
                  })()}
                  {di.accessibility && (
                    <div>
                      <strong>Accessibility:</strong> {di.accessibility.total_violations}{" "}
                      violation(s) ({di.accessibility.critical_count} critical,{" "}
                      {di.accessibility.serious_count} serious) · geometry{" "}
                      <span className="mono">{di.accessibility.geometry_issues}</span> · trend{" "}
                      <span
                        className={`badge ${
                          di.accessibility.trend_direction === "improved"
                            ? "badge-passed"
                            : di.accessibility.trend_direction === "regressed"
                              ? "badge-failed"
                              : "badge-neutral"
                        }`}
                      >
                        {di.accessibility.trend_direction}
                      </span>
                    </div>
                  )}
                  {di.device_compatibility && (
                    <div>
                      <strong>Device Compatibility:</strong>{" "}
                      {di.device_compatibility.disparity_note}{" "}
                      {di.device_compatibility.disparity_detected && (
                        <span className="badge badge-error">DISPARITY</span>
                      )}
                    </div>
                  )}
                  {di.ai_eval && (
                    <div>
                      <strong>AI Evals:</strong> avg score{" "}
                      <span className="mono">{di.ai_eval.avg_score}</span> · cost{" "}
                      <span className="mono">${di.ai_eval.total_cost_usd}</span> · tokens{" "}
                      <span className="mono">{di.ai_eval.total_tokens}</span> · trend{" "}
                      <span
                        className={`badge ${
                          di.ai_eval.quality_trend === "improved"
                            ? "badge-passed"
                            : di.ai_eval.quality_trend === "regressed"
                              ? "badge-failed"
                              : "badge-neutral"
                        }`}
                      >
                        {di.ai_eval.quality_trend}
                      </span>
                    </div>
                  )}
                </div>
              </section>
            )}

          {ds && (
            <section className="panel">
              <div className="panel-header">
                <h3>Release Decision &amp; Coverage</h3>
                <span
                  className={`badge ${
                    ds.release_decision.decision === "GO"
                      ? "badge-passed"
                      : ds.release_decision.decision === "GO_WITH_CONDITIONS"
                        ? "badge-error"
                        : ds.release_decision.decision === "INCONCLUSIVE"
                          ? "badge-neutral"
                          : "badge-failed"
                  }`}
                >
                  {ds.release_decision.decision}
                </span>
              </div>
              <div style={{ marginBottom: 8 }}>
                <strong>{ds.release_decision.summary}</strong> · Project Health:{" "}
                <strong className="mono">{ds.project_health.score}/100</strong> (
                <span className="mono">{ds.project_health.status}</span>)
              </div>
              {ds.requirements_traceability.total_requirements > 0 && (
                <div style={{ marginBottom: 6 }}>
                  <strong>Requirements Traceability:</strong> verified{" "}
                  <span className="mono">
                    {ds.requirements_traceability.verified_coverage_pct ??
                      ds.requirements_traceability.coverage_pct}
                    %
                  </span>
                  {ds.requirements_traceability.linked_coverage_pct !== undefined && (
                    <span>
                      {" "}
                      · linked{" "}
                      <span className="mono">
                        {ds.requirements_traceability.linked_coverage_pct}%
                      </span>
                    </span>
                  )}{" "}
                  ({ds.requirements_traceability.verified_count} verified ·{" "}
                  {ds.requirements_traceability.warning_count ?? 0} warning ·{" "}
                  {ds.requirements_traceability.failing_count} failing ·{" "}
                  {ds.requirements_traceability.skipped_only_count ?? 0} skipped-only ·{" "}
                  {ds.requirements_traceability.uncovered_count} uncovered)
                </div>
              )}
              {ds.coverage_gaps.total_gaps > 0 && (
                <div className="pill-row" style={{ marginBottom: 6 }}>
                  <strong>Coverage Gaps ({ds.coverage_gaps.total_gaps}):</strong>
                  {ds.coverage_gaps.gaps.map((g) => (
                    <span className="badge badge-neutral" key={`${g.gap_type}-${g.target}`}>
                      {g.gap_type}: {g.target}
                    </span>
                  ))}
                </div>
              )}
              {ds.investigation_brief.citations.length > 0 && (
                <div className="muted">
                  <strong>Investigation Brief:</strong> {ds.investigation_brief.summary} (
                  {ds.investigation_brief.citations.length} cited event(s))
                </div>
              )}
            </section>
          )}

          <section className="layer-cards">
            {report.layers.map((layer) => (
              <div className="panel layer-card" key={layer.layer}>
                <div className="layer-title">{layer.layer.toUpperCase()}</div>
                <div className="layer-stats">
                  <span className="emerald">{layer.passed} passed</span>
                  <span className="rose">{layer.failed} failed</span>
                  <span className="amber">{layer.error} error</span>
                  <span className="muted">{formatDuration(layer.duration_ms)}</span>
                </div>
              </div>
            ))}
          </section>

          <section className="charts-grid">
            <div className="panel">
              <div className="panel-header">
                <h3>Execution & Span Timeline</h3>
                <span className="muted">Click a span bar to inspect evidence & W3C traceparent</span>
              </div>
              {filteredEvents.length === 0 ? (
                <p className="muted">No events match the active filters.</p>
              ) : (
                <EChartBox
                  option={buildTimelineChartOption(filteredEvents)}
                  height={timelineHeight}
                  onItemClick={(data) => {
                    if (typeof data.eventId === "string") {
                      const match = events.find((ev) => ev.event_id === data.eventId);
                      if (match) {
                        onSelectEvent(match);
                      }
                    }
                  }}
                />
              )}
            </div>
            <div className="panel">
              <div className="panel-header">
                <h3>Execution Breakdown</h3>
                <span className="muted">P95: {formatDuration(durStats.p95Ms)} · Max: {formatDuration(durStats.maxMs)}</span>
              </div>
              <EChartBox option={buildStatusBreakdownOption(events)} height={timelineHeight} />
            </div>
          </section>

          <section className="panel">
            <div className="panel-header wrap-gap">
              <h3>Execution Events ({filteredEvents.length})</h3>
              <div className="filters-row">
                <div className="search-box">
                  <Search size={14} />
                  <input
                    type="text"
                    placeholder="Filter test or engine..."
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                </div>
                <select value={layerFilter} onChange={(e) => setLayerFilter(e.target.value)}>
                  <option value="all">All Layers</option>
                  {report.layers.map((l) => (
                    <option key={l.layer} value={l.layer}>
                      {l.layer}
                    </option>
                  ))}
                </select>
                <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                  <option value="all">All Statuses</option>
                  <option value="passed">passed</option>
                  <option value="failed">failed</option>
                  <option value="error">error</option>
                  <option value="warn">warn</option>
                  <option value="skipped">skipped</option>
                </select>
              </div>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Status</th>
                    <th>Layer / Engine</th>
                    <th>Test Case</th>
                    <th>Span ID</th>
                    <th>Duration</th>
                    <th>Evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredEvents.map((ev) => (
                    <tr
                      key={ev.event_id}
                      className={ev.event_id === selectedEventId ? "row-selected" : "row-clickable"}
                      onClick={() => onSelectEvent(ev)}
                    >
                      <td>
                        <span className={`badge badge-${ev.status}`}>{ev.status}</span>
                      </td>
                      <td className="mono">
                        {ev.layer}/{ev.engine_name}
                      </td>
                      <td>
                        <div>{ev.test_case}</div>
                        {ev.error && <div className="muted small-err">{ev.error.message}</div>}
                      </td>
                      <td className="mono">{ev.span_id}</td>
                      <td className="mono">{formatDuration(ev.duration_ms)}</td>
                      <td className="mono">{ev.evidence.length}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}

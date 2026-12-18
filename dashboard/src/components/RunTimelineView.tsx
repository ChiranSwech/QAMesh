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
      if (statusFilter !== "all" && ev.status !== statusFilter) {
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

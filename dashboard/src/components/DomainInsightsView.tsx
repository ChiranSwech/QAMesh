import { useMemo, useState } from "react";
import { Cpu, Eye, Gauge, Globe, MonitorSmartphone, Sparkles } from "lucide-react";
import type { EventSchemaV1, RunDetailPayload, ScreenshotGalleryItem } from "../api/types";
import { formatDuration } from "../utils/chartData";
import {
  collectDeviceMatrix,
  extractEventHttpExchanges,
  parseA11yPayloads,
  parseEvalRecords,
  parseExploreData,
  parseK6Summary,
} from "../utils/domainParsers";
import { HttpExchangeCard } from "./HttpExchangeCard";

type DomainSubTab = "all" | "http" | "devices" | "a11y" | "perf" | "evals" | "explore";

interface DomainInsightsViewProps {
  detail: RunDetailPayload;
  onSelectEvent: (event: EventSchemaV1) => void;
  onOpenShot: (shot: ScreenshotGalleryItem) => void;
}

export function DomainInsightsView({
  detail,
  onSelectEvent,
  onOpenShot,
}: DomainInsightsViewProps) {
  const [subTab, setSubTab] = useState<DomainSubTab>("all");

  const { httpEntries, devices, a11yEntries, k6Entries, evalEntries, exploreEntries } =
    useMemo(() => {
      const httpEntries = detail.events.flatMap((ev) =>
        extractEventHttpExchanges(detail, ev).map((exchange) => ({ event: ev, exchange }))
      );
      const devices = collectDeviceMatrix(detail);
      const a11yEntries = detail.events.flatMap((ev) =>
        parseA11yPayloads(detail, ev).map((audit) => ({ event: ev, audit }))
      );
      const k6Entries = detail.events
        .map((ev) => ({ event: ev, data: parseK6Summary(detail, ev) }))
        .filter((item): item is { event: EventSchemaV1; data: NonNullable<ReturnType<typeof parseK6Summary>> } => item.data !== null);
      const evalEntries = detail.events.flatMap((ev) =>
        parseEvalRecords(detail, ev).map((record) => ({ event: ev, record }))
      );
      const exploreEntries = detail.events
        .map((ev) => ({ event: ev, data: parseExploreData(detail, ev) }))
        .filter(
          (
            item
          ): item is { event: EventSchemaV1; data: NonNullable<ReturnType<typeof parseExploreData>> } =>
            item.data !== null
        );
      return { httpEntries, devices, a11yEntries, k6Entries, evalEntries, exploreEntries };
    }, [detail]);

  const tabs: Array<[DomainSubTab, string]> = [
    ["all", "All Domains"],
    ["http", `HTTP & cURL (${httpEntries.length})`],
    ["devices", `Devices (${devices.length})`],
    ["a11y", `Accessibility (${a11yEntries.length})`],
    ["perf", `Performance (${k6Entries.length})`],
    ["evals", `AI Evals (${evalEntries.length})`],
    ["explore", `Explore & Healing (${exploreEntries.length})`],
  ];

  const show = (key: DomainSubTab) => subTab === "all" || subTab === key;
  const hasVisibleContent =
    (show("http") && httpEntries.length > 0) ||
    (show("devices") && devices.length > 0) ||
    (show("a11y") && a11yEntries.length > 0) ||
    (show("perf") && k6Entries.length > 0) ||
    (show("evals") && evalEntries.length > 0) ||
    (show("explore") && exploreEntries.length > 0);

  return (
    <div className="stack">
      <div className="pill-row">
        {tabs.map(([key, label]) => (
          <button
            key={key}
            type="button"
            className={`filter-pill ${subTab === key ? "active" : ""}`}
            onClick={() => setSubTab(key)}
          >
            {label}
          </button>
        ))}
      </div>

      {!hasVisibleContent && (
        <div className="panel">
          <p className="muted">
            No specialized domain insights were recorded for the active filter in this run.
          </p>
        </div>
      )}

      {show("http") && httpEntries.length > 0 && (
        <section className="panel stack-tight">
          <div className="panel-header">
            <h3>
              <Globe size={15} /> HTTP &amp; API Exchanges ({httpEntries.length})
            </h3>
            <span className="muted small">Inspect headers, bodies, and copy cURL</span>
          </div>
          {httpEntries.slice(0, 40).map((entry, idx) => (
            <div key={`${entry.event.event_id}-${idx}`} className="stack-tight">
              <div className="small muted mono">
                Event:{" "}
                <button
                  type="button"
                  className="link-btn mono"
                  onClick={() => onSelectEvent(entry.event)}
                >
                  {entry.event.test_case}
                </button>{" "}
                ({entry.event.layer})
              </div>
              <HttpExchangeCard exchange={entry.exchange} />
            </div>
          ))}
        </section>
      )}

      {show("devices") && devices.length > 0 && (
        <section className="panel">
          <div className="panel-header">
            <h3>
              <MonitorSmartphone size={15} /> Cross-Device &amp; Viewport Matrix ({devices.length})
            </h3>
          </div>
          <div className="domain-grid">
            {devices.map((dev) => {
              const passed = dev.events.filter((e) => e.status === "passed").length;
              const failed = dev.events.filter(
                (e) => e.status === "failed" || e.status === "error"
              ).length;
              const shot = dev.screenshots[0];
              return (
                <div className="domain-card" key={dev.name}>
                  <div className="domain-card-head">
                    <span className="strong">{dev.name}</span>
                    <span className={`badge ${failed ? "badge-failed" : "badge-passed"}`}>
                      {passed}p / {failed}f
                    </span>
                  </div>
                  <div className="mono small muted">
                    {String(dev.info.platform ?? "web")} · {String(dev.info.viewport_width ?? "?")}
                    ×{String(dev.info.viewport_height ?? "?")}
                    {dev.info.is_mobile ? " · mobile" : ""}
                    {dev.info.rtl ? " · RTL" : ""}
                  </div>
                  {shot && (
                    <button
                      type="button"
                      className="shot-preview-btn"
                      onClick={() => onOpenShot(shot)}
                      title="Open screenshot in lightbox"
                    >
                      <img src={shot.url} alt={shot.title} loading="lazy" />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {show("a11y") && a11yEntries.length > 0 && (
        <section className="panel">
          <div className="panel-header">
            <h3>
              <Eye size={15} /> Accessibility WCAG &amp; DOM Geometry ({a11yEntries.length})
            </h3>
          </div>
          <div className="domain-grid">
            {a11yEntries.map(({ event, audit }, idx) => {
              const viols = audit.violations ?? [];
              const geom = audit.geometry?.issues ?? audit.issues ?? [];
              return (
                <div className="domain-card" key={`${event.event_id}-a11y-${idx}`}>
                  <div className="domain-card-head">
                    <button
                      type="button"
                      className="link-btn strong"
                      onClick={() => onSelectEvent(event)}
                    >
                      {event.test_case}
                    </button>
                    <span className="pill mono">{audit.scanner ?? "accessibility"}</span>
                  </div>
                  <div className="mono small">
                    <span className="rose">{viols.length} violations</span> ·{" "}
                    <span className="amber">{geom.length} geometry</span>
                  </div>
                  {viols.slice(0, 5).map((v, vIdx) => (
                    <div key={`${v.id ?? "v"}-${vIdx}`} className="a11y-item">
                      <span
                        className={`badge ${
                          v.impact === "critical" || v.impact === "serious"
                            ? "badge-failed"
                            : "badge-error"
                        }`}
                      >
                        {v.impact ?? "issue"}
                      </span>{" "}
                      <span className="mono small strong">{v.id}</span>{" "}
                      <span className="small muted">{v.help ?? v.description ?? ""}</span>
                    </div>
                  ))}
                  {geom.slice(0, 5).map((g, gIdx) => (
                    <div key={`geom-${gIdx}`} className="small amber mono">
                      [{g.check ?? "geometry"}] {g.message ?? g.element ?? ""}
                    </div>
                  ))}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {show("perf") && k6Entries.length > 0 && (
        <section className="panel">
          <div className="panel-header">
            <h3>
              <Gauge size={15} /> Performance Profiles &amp; SLA Gates ({k6Entries.length})
            </h3>
          </div>
          <div className="domain-grid">
            {k6Entries.map(({ event, data }) => {
              const m = event.metrics;
              const p90 = m.http_req_duration_p90 ?? 0;
              const p95 =
                m.http_req_duration_p95 ??
                m["http_req_duration{expected_response:true}_p95"] ??
                0;
              const avg = m.http_req_duration_avg ?? 0;
              const rps = m.http_reqs_rate ?? 0;
              const checks = m.checks_rate ?? m.checks_value ?? 1;
              const errRate = m.http_req_failed_rate ?? m.http_req_failed_value ?? 0;
              const viols = Array.isArray(event.metadata.sla_violations)
                ? (event.metadata.sla_violations as Array<{ message?: string }>)
                : [];
              return (
                <div className="domain-card" key={event.event_id}>
                  <div className="domain-card-head">
                    <button
                      type="button"
                      className="link-btn strong"
                      onClick={() => onSelectEvent(event)}
                    >
                      {event.test_case}
                    </button>
                    <span className={`badge badge-${event.status}`}>{event.status}</span>
                  </div>
                  <div className="metrics-pills">
                    <span className="pill mono">avg: {formatDuration(avg)}</span>
                    <span className="pill mono">p90: {formatDuration(p90)}</span>
                    <span className="pill mono">p95: {formatDuration(p95)}</span>
                    <span className="pill mono">RPS: {Number(rps).toFixed(1)}/s</span>
                    <span className="pill mono">err: {(Number(errRate) * 100).toFixed(2)}%</span>
                    <span className="pill mono">checks: {(Number(checks) * 100).toFixed(1)}%</span>
                  </div>
                  {data.timeseries && typeof data.timeseries.point_count === "number" && (
                    <div className="small muted mono">
                      Time-series samples: {data.timeseries.point_count}
                    </div>
                  )}
                  {viols.length > 0 ? (
                    viols.map((v, vIdx) => (
                      <div key={vIdx} className="small rose">
                        SLA Violation: {v.message}
                      </div>
                    ))
                  ) : (
                    <div className="small emerald">All SLA gates passed</div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {show("evals") && evalEntries.length > 0 && (
        <section className="panel">
          <div className="panel-header">
            <h3>
              <Cpu size={15} /> AI / LLM Evaluations ({evalEntries.length})
            </h3>
          </div>
          <div className="domain-grid">
            {evalEntries.map(({ event, record }) => (
              <div className="domain-card" key={`${event.event_id}-${record.case_name}`}>
                <div className="domain-card-head">
                  <button
                    type="button"
                    className="link-btn strong"
                    onClick={() => onSelectEvent(event)}
                  >
                    {record.case_name}
                  </button>
                  <span className={`badge ${record.passed ? "badge-passed" : "badge-failed"}`}>
                    {(record.overall_score * 100).toFixed(1)}%
                  </span>
                </div>
                <div className="metrics-pills">
                  <span className="badge badge-neutral">{record.framework}</span>
                  {record.evaluation_mode && (
                    <span className="badge badge-neutral">{record.evaluation_mode}</span>
                  )}
                  {(record.metrics ?? []).map((m) => (
                    <span
                      key={m.metric_name}
                      className={`pill mono ${m.passed ? "emerald" : "rose"}`}
                    >
                      {m.metric_name}: {m.score.toFixed(2)}
                    </span>
                  ))}
                </div>
                {record.prompt && (
                  <div className="small muted">
                    <strong>Prompt:</strong> {record.prompt}
                  </div>
                )}
                {record.actual_output && (
                  <div className="small">
                    <strong>Actual:</strong> {record.actual_output}
                  </div>
                )}
                {record.expected_output && (
                  <div className="small emerald">
                    <strong>Expected:</strong> {record.expected_output}
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {show("explore") && exploreEntries.length > 0 && (
        <section className="panel">
          <div className="panel-header">
            <h3>
              <Sparkles size={15} /> Autonomous Exploration &amp; Self-Healing Proposals
            </h3>
          </div>
          <div className="domain-grid">
            {exploreEntries.map(({ event, data }) => (
              <div className="domain-card" key={event.event_id}>
                <div className="domain-card-head">
                  <button
                    type="button"
                    className="link-btn strong"
                    onClick={() => onSelectEvent(event)}
                  >
                    {event.test_case}
                  </button>
                  <div style={{ display: "flex", gap: "0.35rem", alignItems: "center" }}>
                    <span className="badge badge-neutral">
                      {String(event.metadata.execution_mode ?? "deterministic_dom")}
                    </span>
                    <span className={`badge badge-${event.status}`}>{event.status}</span>
                  </div>
                </div>
                {data.trace && (
                  <div className="small muted mono">
                    Visited: {(data.trace.visited_urls ?? []).join(", ")} (
                    {(data.trace.steps ?? []).length} steps · {data.trace.visual_issue_count ?? 0}{" "}
                    visual issues)
                  </div>
                )}
                {data.proposals.map((prop, idx) => (
                  <div key={prop.proposal_id ?? idx} className="healing-card">
                    <div className="domain-card-head">
                      <span className="small strong">{prop.target_test ?? "Healing Proposal"}</span>
                      <span className="badge badge-error">
                        {Math.round((prop.confidence ?? 0) * 100)}% ·{" "}
                        {prop.status ?? "pending_approval"}
                      </span>
                    </div>
                    {prop.rationale && <div className="small muted">{prop.rationale}</div>}
                    <div className="mono small">
                      <div className="rose">- {prop.original_selector}</div>
                      <div className="emerald">+ {prop.proposed_selector}</div>
                    </div>
                    {prop.patch_diff && <pre className="code-block">{prop.patch_diff}</pre>}
                  </div>
                ))}
                {data.draftContent && (
                  <details>
                    <summary className="small strong summary-toggle">
                      Compiled Draft ({data.draftContent.path.split(/[\\/]/).pop()})
                    </summary>
                    <pre className="code-block">{data.draftContent.content}</pre>
                  </details>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

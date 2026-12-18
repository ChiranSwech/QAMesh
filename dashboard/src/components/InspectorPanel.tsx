import { Download, FileCode, GitBranch, Image, Maximize2, ShieldAlert } from "lucide-react";
import type {
  EventSchemaV1,
  EvidenceExcerpt,
  RunDetailPayload,
  ScreenshotGalleryItem,
  TraceDetailPayload,
} from "../api/types";
import { formatDuration } from "../utils/chartData";
import {
  extractEventHttpExchanges,
  parseA11yPayloads,
  parseEvalRecords,
  parseExploreData,
} from "../utils/domainParsers";
import { HttpExchangeCard } from "./HttpExchangeCard";

interface InspectorPanelProps {
  runDetail: RunDetailPayload | null;
  event: EventSchemaV1 | null;
  traceDetail: TraceDetailPayload | null;
  evidenceExcerpts: Record<string, EvidenceExcerpt>;
  evidenceUrls: Record<string, string>;
  onSelectSpanEvent: (runId: string, eventId: string) => void;
  onOpenShot: (shot: ScreenshotGalleryItem) => void;
}

export function InspectorPanel({
  runDetail,
  event,
  traceDetail,
  evidenceExcerpts,
  evidenceUrls,
  onSelectSpanEvent,
  onOpenShot,
}: InspectorPanelProps) {
  if (!event && !traceDetail) {
    return (
      <aside className="panel inspector-panel">
        <h3>Evidence & Trace Inspector</h3>
        <p className="muted">
          Select any run event or trace span to inspect screenshots, Playwright trace archives,
          redacted network payloads, and W3C traceparent correlation.
        </p>
      </aside>
    );
  }

  const traceparent =
    event && typeof event.metadata.traceparent === "string"
      ? event.metadata.traceparent
      : event
        ? `00-${event.trace_id}-${event.span_id}-01`
        : null;

  const correlatedTraceparents =
    event && Array.isArray(event.metadata.correlated_traceparents)
      ? (event.metadata.correlated_traceparents as string[])
      : [];

  const httpExchanges =
    event && runDetail ? extractEventHttpExchanges(runDetail, event) : [];
  const a11yAudits = event && runDetail ? parseA11yPayloads(runDetail, event) : [];
  const evalRecords = event && runDetail ? parseEvalRecords(runDetail, event) : [];
  const exploreData = event && runDetail ? parseExploreData(runDetail, event) : null;
  const slaViolations =
    event && Array.isArray(event.metadata.sla_violations)
      ? (event.metadata.sla_violations as Array<{ metric?: string; message?: string }>)
      : [];

  return (
    <aside className="panel inspector-panel">
      <h3>Evidence & Trace Inspector</h3>

      {event && (
        <div className="inspector-section">
          <div className="inspector-title">
            <span className={`badge badge-${event.status}`}>{event.status}</span>
            <span className="strong">{event.test_case}</span>
          </div>
          <dl className="facts-grid">
            <dt>Layer / Engine</dt>
            <dd className="mono">
              {event.layer} / {event.engine_name}
            </dd>
            <dt>Suite</dt>
            <dd className="mono">{event.suite_name}</dd>
            <dt>Duration</dt>
            <dd className="mono">{formatDuration(event.duration_ms)}</dd>
            {Object.keys(event.device_info).length > 0 && (
              <>
                <dt>Device / Profile</dt>
                <dd className="mono wrap-break">
                  {String(event.device_info.profile_name ?? event.device_info.browser ?? "device")}
                  {event.device_info.platform ? ` · ${String(event.device_info.platform)}` : ""}
                  {event.device_info.viewport_width && event.device_info.viewport_height
                    ? ` · ${String(event.device_info.viewport_width)}x${String(event.device_info.viewport_height)}`
                    : ""}
                </dd>
              </>
            )}
            <dt>traceparent</dt>
            <dd className="mono wrap-break">{traceparent}</dd>
            {event.parent_span_id && (
              <>
                <dt>Parent Span</dt>
                <dd className="mono">{event.parent_span_id}</dd>
              </>
            )}
            {event.error_fingerprint && (
              <>
                <dt>Fingerprint</dt>
                <dd className="mono rose">{event.error_fingerprint}</dd>
              </>
            )}
          </dl>

          {correlatedTraceparents.length > 0 && (
            <div className="subbox">
              <div className="subbox-title">Backend Echoed traceparents</div>
              {correlatedTraceparents.map((tp) => (
                <div className="mono small" key={tp}>
                  {tp}
                </div>
              ))}
            </div>
          )}

          {event.error && (
            <div className="error-box">
              <div className="error-head">
                <ShieldAlert size={15} /> {event.error.error_type}: {event.error.message}
              </div>
              {event.error.stack_trace && (
                <pre className="code-block">{event.error.stack_trace}</pre>
              )}
            </div>
          )}

          {slaViolations.length > 0 && (
            <div className="subbox">
              <div className="subbox-title">Performance SLA Violations ({slaViolations.length})</div>
              {slaViolations.map((v, idx) => (
                <div className="error-box" key={`sla-${idx}`}>
                  <div className="error-head">
                    {v.metric ?? "SLA"}: {v.message ?? "Threshold exceeded"}
                  </div>
                </div>
              ))}
            </div>
          )}

          {Object.keys(event.metrics).length > 0 && (
            <div className="subbox">
              <div className="subbox-title">Metrics</div>
              <div className="metrics-pills">
                {Object.entries(event.metrics).map(([k, v]) => (
                  <span className="pill mono" key={k}>
                    {k}: {v}
                  </span>
                ))}
              </div>
            </div>
          )}

          {httpExchanges.length > 0 && (
            <div className="subbox">
              <div className="subbox-title">HTTP Exchanges &amp; cURL ({httpExchanges.length})</div>
              {httpExchanges.map((ex, idx) => (
                <HttpExchangeCard key={`${ex.url}-${idx}`} exchange={ex} />
              ))}
            </div>
          )}

          {a11yAudits.length > 0 && (
            <div className="subbox">
              <div className="subbox-title">Accessibility Summary ({a11yAudits.length})</div>
              {a11yAudits.map((audit, idx) => {
                const viols = audit.violations ?? [];
                const geom = audit.geometry?.issues ?? audit.issues ?? [];
                return (
                  <div className="evidence-card" key={`a11y-${idx}`}>
                    <div className="evidence-head">
                      <span className="small strong">{audit.scanner ?? "accessibility"}</span>
                      <span className="mono small">
                        <span className="rose">{viols.length} violations</span> ·{" "}
                        <span className="amber">{geom.length} geometry</span>
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {evalRecords.length > 0 && (
            <div className="subbox">
              <div className="subbox-title">AI Evaluation Scorecard</div>
              {evalRecords.map((rec, idx) => (
                <div className="evidence-card" key={`eval-${idx}`}>
                  <div className="evidence-head">
                    <span className="small strong">{rec.case_name}</span>
                    <span className={`badge ${rec.passed ? "badge-passed" : "badge-failed"}`}>
                      {(rec.overall_score * 100).toFixed(1)}%
                    </span>
                  </div>
                  <div className="metrics-pills">
                    <span className="badge badge-neutral">{rec.framework}</span>
                    {rec.evaluation_mode && (
                      <span className="badge badge-neutral">{rec.evaluation_mode}</span>
                    )}
                  </div>
                  {rec.prompt && (
                    <div className="small muted">
                      <strong>Prompt:</strong> {rec.prompt}
                    </div>
                  )}
                  {rec.actual_output && (
                    <div className="small">
                      <strong>Actual:</strong> {rec.actual_output}
                    </div>
                  )}
                  {rec.expected_output && (
                    <div className="small emerald">
                      <strong>Expected:</strong> {rec.expected_output}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}

          {exploreData && exploreData.proposals.length > 0 && (
            <div className="subbox">
              <div className="subbox-title">
                Non-Silent Healing Proposals ({exploreData.proposals.length})
              </div>
              {exploreData.proposals.map((prop, idx) => (
                <div className="healing-card" key={prop.proposal_id ?? idx}>
                  <div className="domain-card-head">
                    <span className="small strong">{prop.target_test ?? "Selector Proposal"}</span>
                    <span className="badge badge-error">
                      {Math.round((prop.confidence ?? 0) * 100)}% ·{" "}
                      {prop.status ?? "pending_approval"}
                    </span>
                  </div>
                  <div className="mono small">
                    <div className="rose">- {prop.original_selector}</div>
                    <div className="emerald">+ {prop.proposed_selector}</div>
                  </div>
                  {prop.patch_diff && <pre className="code-block">{prop.patch_diff}</pre>}
                </div>
              ))}
            </div>
          )}

          <div className="subbox">
            <div className="subbox-title">Artifacts & Evidence ({event.evidence.length})</div>
            {event.evidence.length === 0 ? (
              <p className="muted small">No artifacts attached to this event.</p>
            ) : (
              <div className="evidence-list">
                {event.evidence.map((ref) => {
                  const url = evidenceUrls[ref.evidence_id] ?? `/api/evidence/${ref.evidence_id}`;
                  const excerpt = evidenceExcerpts[ref.evidence_id];
                  const isImage =
                    ref.kind === "screenshot" || ref.media_type.startsWith("image/");
                  return (
                    <div className="evidence-card" key={ref.evidence_id}>
                      <div className="evidence-head">
                        <span className="mono badge badge-neutral">
                          {isImage ? <Image size={12} /> : <FileCode size={12} />} {ref.kind}
                        </span>
                        <a className="download-link" href={url} download>
                          <Download size={13} /> Open / Download
                        </a>
                      </div>
                      <div className="muted mono small wrap-break">{ref.path}</div>
                      {ref.sha256 && (
                        <div className="muted mono small">
                          sha256: {ref.sha256.slice(0, 16)}...
                          {excerpt?.integrity_verified === false && (
                            <span className="rose strong"> · INTEGRITY MISMATCH</span>
                          )}
                          {excerpt?.integrity_verified === true && (
                            <span className="emerald strong"> · VERIFIED</span>
                          )}
                        </div>
                      )}
                      {excerpt?.exists === false && (
                        <div className="rose small strong">Artifact file missing on disk</div>
                      )}
                      {isImage && excerpt?.exists !== false && (
                        <button
                          type="button"
                          className="shot-preview shot-preview-btn"
                          onClick={() =>
                            onOpenShot({
                              evidenceId: ref.evidence_id,
                              url,
                              title: `${event.test_case} · ${ref.description ?? ref.path}`,
                              sha256: ref.sha256,
                              integrityVerified: excerpt?.integrity_verified ?? null,
                            })
                          }
                          title="Click to inspect screenshot in Lightbox"
                        >
                          <img src={url} alt={ref.description ?? ref.path} loading="lazy" />
                          <span className="shot-zoom-hint small">
                            <Maximize2 size={12} /> Zoom in Lightbox
                          </span>
                        </button>
                      )}
                      {excerpt?.excerpt && <pre className="code-block">{excerpt.excerpt}</pre>}
                      {ref.kind === "trace" && (
                        <div className="muted small">
                          Inspect locally via <code>npx playwright show-trace {ref.path}</code>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {traceDetail && (
        <div className="inspector-section">
          <div className="subbox-title">
            <GitBranch size={14} /> Cross-Layer Trace Correlation (
            {traceDetail.trace_report.trace_id.slice(0, 12)}...)
          </div>
          <div className="muted small">
            Layers:{" "}
            {traceDetail.correlated.layers_present.map((l) => l.toUpperCase()).join(", ") || "none"}
          </div>
          <div className="trace-spans-list">
            {traceDetail.trace_report.spans.map((span) => (
              <button
                key={span.event_id}
                className={`trace-span-btn ${event?.event_id === span.event_id ? "active" : ""}`}
                onClick={() => onSelectSpanEvent(span.run_id, span.event_id)}
              >
                <span className={`badge badge-${span.status}`}>{span.status}</span>
                <span className="mono">{span.layer}</span>
                <span className="span-name">{span.test_case}</span>
                <span className="mono muted">{formatDuration(span.duration_ms)}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </aside>
  );
}

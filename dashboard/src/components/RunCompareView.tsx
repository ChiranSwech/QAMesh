import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, ArrowLeftRight } from "lucide-react";
import { dashboardClient } from "../api/client";
import type { RunDetailPayload, RunRecord } from "../api/types";
import { formatDuration } from "../utils/chartData";
import { computeRunDiff } from "../utils/domainParsers";

interface RunCompareViewProps {
  runs: RunRecord[];
  onOpenRunEvent: (runId: string, eventId: string) => void;
  onBack: () => void;
}

export function RunCompareView({ runs, onOpenRunEvent, onBack }: RunCompareViewProps) {
  const [runAId, setRunAId] = useState<string>(runs[1]?.run_id ?? runs[0]?.run_id ?? "");
  const [runBId, setRunBId] = useState<string>(runs[0]?.run_id ?? "");
  const [cache, setCache] = useState<Record<string, RunDetailPayload>>({});
  const [loadingIds, setLoadingIds] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const missing = [...new Set([runAId, runBId].filter((id) => id && !(id in cache)))];
    if (missing.length === 0) {
      return;
    }
    let cancelled = false;
    setLoadingIds(true);
    setError(null);
    Promise.all(missing.map((id) => dashboardClient.loadRunDetail(id)))
      .then((results) => {
        if (cancelled) {
          return;
        }
        setCache((prev) => {
          const next = { ...prev };
          for (const det of results) {
            next[det.report.run.run_id] = det;
          }
          return next;
        });
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoadingIds(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [runAId, runBId]); // eslint-disable-line react-hooks/exhaustive-deps

  const diff = useMemo(() => {
    const detA = cache[runAId];
    const detB = cache[runBId];
    if (!detA || !detB) {
      return null;
    }
    return computeRunDiff(detA, detB);
  }, [cache, runAId, runBId]);

  if (runs.length < 2) {
    return (
      <div className="panel">
        <button className="ghost-btn" type="button" onClick={onBack}>
          <ArrowLeft size={15} /> Back to Trends
        </button>
        <h3>Run Comparison Diff</h3>
        <p className="muted">At least 2 stored runs are required to compare regressions and latency deltas.</p>
      </div>
    );
  }

  return (
    <div className="stack">
      <div className="subbar">
        <button className="ghost-btn" type="button" onClick={onBack}>
          <ArrowLeft size={15} /> Back to Trends
        </button>
        <div className="filters-row">
          <label className="small muted">
            Baseline (A):{" "}
            <select value={runAId} onChange={(e) => setRunAId(e.target.value)}>
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_id} ({r.status})
                </option>
              ))}
            </select>
          </label>
          <ArrowLeftRight size={15} className="muted" />
          <label className="small muted">
            Candidate (B):{" "}
            <select value={runBId} onChange={(e) => setRunBId(e.target.value)}>
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_id} ({r.status})
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {error && (
        <div className="banner-error">
          <strong>Failed loading comparison runs:</strong> {error}
        </div>
      )}

      {loadingIds && !diff && <div className="panel">Loading run details for comparison...</div>}

      {diff && (
        <>
          <section className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">New Regressions</div>
              <div className="kpi-value rose">{diff.regressions.length}</div>
              <div className="kpi-sub">Passed in A → Failed/Error in B</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Fixes</div>
              <div className="kpi-value emerald">{diff.fixes.length}</div>
              <div className="kpi-sub">Failed/Error in A → Passed in B</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Added Tests</div>
              <div className="kpi-value">{diff.added.length}</div>
              <div className="kpi-sub">New in candidate run</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Removed Tests</div>
              <div className="kpi-value">{diff.removed.length}</div>
              <div className="kpi-sub">Missing from candidate run</div>
            </div>
          </section>

          {diff.regressions.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3 className="rose">New Regressions ({diff.regressions.length})</h3>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Test Case</th>
                      <th>Layer / Engine</th>
                      <th>Baseline A</th>
                      <th>Candidate B</th>
                      <th>Error</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diff.regressions.map(({ eventA, eventB }) => (
                      <tr key={eventB.event_id}>
                        <td>
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => onOpenRunEvent(diff.runBId, eventB.event_id)}
                          >
                            {eventB.test_case}
                          </button>
                        </td>
                        <td className="mono">
                          {eventB.layer}/{eventB.engine_name}
                        </td>
                        <td>
                          <span className={`badge badge-${eventA.status}`}>{eventA.status}</span>
                        </td>
                        <td>
                          <span className={`badge badge-${eventB.status}`}>{eventB.status}</span>
                        </td>
                        <td className="small rose">{eventB.error?.message ?? "-"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {diff.fixes.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3 className="emerald">Fixed Tests ({diff.fixes.length})</h3>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Test Case</th>
                      <th>Layer / Engine</th>
                      <th>Baseline A</th>
                      <th>Candidate B</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diff.fixes.map(({ eventA, eventB }) => (
                      <tr key={eventB.event_id}>
                        <td>
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => onOpenRunEvent(diff.runBId, eventB.event_id)}
                          >
                            {eventB.test_case}
                          </button>
                        </td>
                        <td className="mono">
                          {eventB.layer}/{eventB.engine_name}
                        </td>
                        <td>
                          <span className={`badge badge-${eventA.status}`}>{eventA.status}</span>
                        </td>
                        <td>
                          <span className={`badge badge-${eventB.status}`}>{eventB.status}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {diff.added.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3>Added Tests ({diff.added.length})</h3>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Test Case</th>
                      <th>Layer / Engine</th>
                      <th>Candidate B</th>
                      <th>Duration</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diff.added.map((eventB) => (
                      <tr key={eventB.event_id}>
                        <td>
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => onOpenRunEvent(diff.runBId, eventB.event_id)}
                          >
                            {eventB.test_case}
                          </button>
                        </td>
                        <td className="mono">
                          {eventB.layer}/{eventB.engine_name}
                        </td>
                        <td>
                          <span className={`badge badge-${eventB.status}`}>{eventB.status}</span>
                        </td>
                        <td className="mono">{formatDuration(eventB.duration_ms)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {diff.removed.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3>Removed Tests ({diff.removed.length})</h3>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Test Case</th>
                      <th>Layer / Engine</th>
                      <th>Baseline A</th>
                      <th>Duration</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diff.removed.map((eventA) => (
                      <tr key={eventA.event_id}>
                        <td>
                          <button
                            type="button"
                            className="link-btn"
                            onClick={() => onOpenRunEvent(diff.runAId, eventA.event_id)}
                          >
                            {eventA.test_case}
                          </button>
                        </td>
                        <td className="mono">
                          {eventA.layer}/{eventA.engine_name}
                        </td>
                        <td>
                          <span className={`badge badge-${eventA.status}`}>{eventA.status}</span>
                        </td>
                        <td className="mono">{formatDuration(eventA.duration_ms)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          <section className="panel">
            <div className="panel-header">
              <h3>Duration Deltas ({diff.deltas.length} matched tests)</h3>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Test Case</th>
                    <th>Baseline Duration</th>
                    <th>Candidate Duration</th>
                    <th>Delta</th>
                  </tr>
                </thead>
                <tbody>
                  {diff.deltas.slice(0, 40).map((row) => (
                    <tr key={row.testKey}>
                      <td>
                        <button
                          type="button"
                          className="link-btn mono"
                          onClick={() => onOpenRunEvent(diff.runBId, row.eventB.event_id)}
                        >
                          {row.testKey}
                        </button>
                      </td>
                      <td className="mono">{formatDuration(row.durationAMs)}</td>
                      <td className="mono">{formatDuration(row.durationBMs)}</td>
                      <td
                        className={`mono ${
                          row.diffMs > 200 ? "amber" : row.diffMs < -200 ? "emerald" : "muted"
                        }`}
                      >
                        {row.diffMs >= 0 ? "+" : ""}
                        {formatDuration(row.diffMs)}
                      </td>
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

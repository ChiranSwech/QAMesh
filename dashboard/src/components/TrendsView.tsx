import { Activity, AlertTriangle, CheckCircle2, Clock, Layers } from "lucide-react";
import type { DashboardOverview } from "../api/types";
import { buildLayerBreakdownOption, buildTrendsChartOption, formatDuration } from "../utils/chartData";
import { LazyEChartBox as EChartBox } from "./LazyEChartBox";

interface TrendsViewProps {
  overview: DashboardOverview;
  onSelectRun: (runId: string) => void;
  onSelectTrace: (traceId: string) => void;
}

export function TrendsView({ overview, onSelectRun, onSelectTrace }: TrendsViewProps) {
  const { trends, runs } = overview;
  const execRate = trends.executed_pass_rate ?? trends.overall_pass_rate;
  const passPct = (execRate * 100).toFixed(1);
  const histConf =
    trends.history_confidence ?? (trends.total_runs < 2 ? "insufficient" : "low");
  const layerCount = Object.keys(trends.layer_pass_rates).length;

  return (
    <div className="stack">
      <section className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">
            <Activity size={15} /> Stored Runs
          </div>
          <div className="kpi-value">{trends.total_runs}</div>
          <div className="kpi-sub">Window: last {trends.window_size} runs</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">
            <CheckCircle2 size={15} /> Executed Pass Rate
          </div>
          <div className="kpi-value emerald">{passPct}%</div>
          <div className="kpi-sub">
            {histConf} confidence
            {trends.skipped_events ? ` · ${trends.skipped_events} skipped excl.` : ""}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">
            <Clock size={15} /> Avg Run Duration
          </div>
          <div className="kpi-value">{formatDuration(trends.average_duration_ms)}</div>
          <div className="kpi-sub">End-to-end orchestration</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">
            <Layers size={15} /> Active Layers
          </div>
          <div className="kpi-value">{layerCount}</div>
          <div className="kpi-sub">{overview.engines.length} registered engines</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">
            <AlertTriangle size={15} /> Failure Clusters
          </div>
          <div className="kpi-value rose">{trends.top_failure_fingerprints.length}</div>
          <div className="kpi-sub">Grouped by error_fingerprint</div>
        </div>
      </section>

      {trends.total_runs === 0 ? (
        <div className="panel empty-panel">
          <h3>No Execution Runs Recorded Yet</h3>
          <p>
            Run <code>qamesh run --engine dummy</code> or your Playwright/API suites to populate
            historical trends, execution timelines, and evidence artifacts.
          </p>
        </div>
      ) : (
        <>
          <section className="charts-grid">
            <div className="panel">
              <div className="panel-header">
                <h3>Historical Pass / Fail Trends</h3>
                <span className="muted">Click any bar to inspect run</span>
              </div>
              <EChartBox
                option={buildTrendsChartOption(trends)}
                height={290}
                onItemClick={(data) => {
                  if (typeof data.runId === "string") {
                    onSelectRun(data.runId);
                  }
                }}
              />
            </div>

            <div className="panel">
              <div className="panel-header">
                <h3>Layer Pass Rates</h3>
                <span className="muted">Cross-layer stability</span>
              </div>
              <EChartBox option={buildLayerBreakdownOption(trends.layer_pass_rates)} height={290} />
            </div>
          </section>

          <section className="panel">
            <div className="panel-header">
              <h3>Recent Runs</h3>
              <span className="muted">{runs.length} shown</span>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Run ID</th>
                    <th>Status</th>
                    <th>Engines</th>
                    <th>Trace ID</th>
                    <th>Events</th>
                    <th>Duration</th>
                    <th>Started</th>
                  </tr>
                </thead>
                <tbody>
                  {runs.map((run) => (
                    <tr key={run.run_id}>
                      <td>
                        <button className="link-btn mono" onClick={() => onSelectRun(run.run_id)}>
                          {run.run_id}
                        </button>
                      </td>
                      <td>
                        <span className={`badge badge-${run.status}`}>{run.status}</span>
                      </td>
                      <td>{run.engines.join(", ")}</td>
                      <td>
                        <button
                          className="link-btn mono"
                          onClick={() => onSelectTrace(run.trace_id)}
                          title={run.trace_id}
                        >
                          {run.trace_id.slice(0, 12)}...
                        </button>
                      </td>
                      <td>
                        <span className="emerald">{run.passed_events}p</span> /{" "}
                        <span className="rose">{run.failed_events}f</span> /{" "}
                        <span className="amber">{run.error_events}e</span> ({run.total_events})
                      </td>
                      <td className="mono">{formatDuration(run.duration_ms)}</td>
                      <td className="muted mono">{new Date(run.started_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          {trends.top_failure_fingerprints.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <h3>Recurring Failure Clusters</h3>
                <span className="muted">Deduplicated by error_fingerprint</span>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Fingerprint</th>
                      <th>Error Type</th>
                      <th>Message</th>
                      <th>Occurrences</th>
                      <th>Engines</th>
                    </tr>
                  </thead>
                  <tbody>
                    {trends.top_failure_fingerprints.map((item) => (
                      <tr key={item.fingerprint}>
                        <td className="mono">{item.fingerprint}</td>
                        <td className="mono amber">{item.error_type}</td>
                        <td>{item.message}</td>
                        <td className="mono">{item.count}</td>
                        <td>{item.engines.join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {overview.flakiness &&
            overview.flakiness.insights.some((i) => i.classification !== "stable") && (
              <section className="panel">
                <div className="panel-header">
                  <h3>Flakiness &amp; Stability Intelligence</h3>
                  <span className="muted">
                    {overview.flakiness.flaky_tests} flaky ·{" "}
                    {overview.flakiness.regressed_tests ?? 0} regressed ·{" "}
                    {overview.flakiness.fixed_tests ?? 0} fixed ·{" "}
                    {overview.flakiness.consistently_failing_tests} consistently failing across{" "}
                    {overview.flakiness.runs_analyzed} run(s)
                  </span>
                </div>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Test Key</th>
                        <th>Classification</th>
                        <th>Flake Rate</th>
                        <th>Flips</th>
                        <th>Pass / Total</th>
                      </tr>
                    </thead>
                    <tbody>
                      {overview.flakiness.insights
                        .filter((ins) => ins.classification !== "stable")
                        .slice(0, 15)
                        .map((ins) => (
                          <tr key={ins.test_key}>
                            <td className="mono">{ins.test_key}</td>
                            <td>
                              <span
                                className={`badge ${
                                  ins.classification === "flaky"
                                    ? "badge-error"
                                    : ins.classification === "fixed" || ins.classification === "stable"
                                      ? "badge-passed"
                                      : "badge-failed"
                                }`}
                              >
                                {ins.classification}
                              </span>
                            </td>
                            <td className="mono">{(ins.flake_rate * 100).toFixed(0)}%</td>
                            <td className="mono">{ins.transitions}</td>
                            <td className="mono">
                              {ins.passed_count}/{ins.total_executions}
                            </td>
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>
                {overview.flakiness.insights_truncated && (
                  <p className="muted small">
                    Summary counts cover all {overview.flakiness.total_unique_tests} tests. Showing the highest-priority {overview.flakiness.insights.length} insights.
                  </p>
                )}
              </section>
            )}
        </>
      )}
    </div>
  );
}

import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { ArrowLeftRight, RefreshCw, ShieldCheck, Terminal } from "lucide-react";
import { dashboardClient, type DataSourceMode } from "./api/client";
import type {
  DashboardOverview,
  EventSchemaV1,
  RunDetailPayload,
  RunEventFilters,
  ScreenshotGalleryItem,
  TraceDetailPayload,
} from "./api/types";
import { collectRunScreenshots } from "./utils/domainParsers";

const InspectorPanel = lazy(() =>
  import("./components/InspectorPanel").then((m) => ({ default: m.InspectorPanel }))
);
const LightboxModal = lazy(() =>
  import("./components/LightboxModal").then((m) => ({ default: m.LightboxModal }))
);
const RunCompareView = lazy(() =>
  import("./components/RunCompareView").then((m) => ({ default: m.RunCompareView }))
);
const RunTimelineView = lazy(() =>
  import("./components/RunTimelineView").then((m) => ({ default: m.RunTimelineView }))
);
const TrendsView = lazy(() =>
  import("./components/TrendsView").then((m) => ({ default: m.TrendsView }))
);

export function App() {
  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [dataMode, setDataMode] = useState<DataSourceMode>("live");
  const [selectedRun, setSelectedRun] = useState<RunDetailPayload | null>(null);
  const [selectedEvent, setSelectedEvent] = useState<EventSchemaV1 | null>(null);
  const [selectedTrace, setSelectedTrace] = useState<TraceDetailPayload | null>(null);
  const [compareMode, setCompareMode] = useState<boolean>(false);
  const [lightboxIndex, setLightboxIndex] = useState<number | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [tokenInput, setTokenInput] = useState<string>("");

  const loadInitial = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await dashboardClient.loadOverview(50);
      setOverview(res.data);
      setDataMode(res.mode);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  const openRun = useCallback(async (runId: string, focusEventId?: string) => {
    setError(null);
    setCompareMode(false);
    setLightboxIndex(null);
    try {
      const detail = await dashboardClient.loadRunDetail(runId, focusEventId);
      setSelectedRun(detail);
      const target = focusEventId
        ? detail.events.find((ev) => ev.event_id === focusEventId)
        : detail.events.find((ev) => ev.status === "failed" || ev.status === "error") ??
          detail.events[0];
      setSelectedEvent(target ?? null);
      setSelectedTrace(null);
      window.location.hash = `#/runs/${encodeURIComponent(runId)}`;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const loadRunEventPage = useCallback(
    async (cursor: string | null, filters: RunEventFilters) => {
      const runId = selectedRun?.report.run.run_id;
      if (!runId) return;
      try {
        const page = await dashboardClient.loadRunEventPage(runId, cursor, filters);
        setSelectedRun((current) =>
          current?.report.run.run_id === runId ? { ...current, ...page } : current
        );
        setSelectedEvent((current) => {
          if (current && page.events.some((event) => event.event_id === current.event_id)) {
            return current;
          }
          return page.events[0] ?? null;
        });
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    [selectedRun?.report.run.run_id]
  );

  const openTrace = useCallback(async (traceId: string) => {
    setError(null);
    setCompareMode(false);
    setLightboxIndex(null);
    try {
        const trace = await dashboardClient.loadTraceDetail(traceId);
        setSelectedTrace(trace);
        const firstRun = trace.trace_report.runs[0];
        if (firstRun) {
          const detail = await dashboardClient.loadRunDetail(firstRun.run_id);
          setSelectedRun(detail);
          setSelectedEvent(detail.events[0] ?? null);
        }
        window.location.hash = `#/traces/${encodeURIComponent(traceId)}`;
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    []
  );

  const backToTrends = useCallback(() => {
    setSelectedRun(null);
    setSelectedEvent(null);
    setSelectedTrace(null);
    setCompareMode(false);
    setLightboxIndex(null);
    window.location.hash = "#/";
  }, []);

  const runScreenshots = useMemo(
    () => (selectedRun ? collectRunScreenshots(selectedRun) : []),
    [selectedRun]
  );

  const openShotInLightbox = useCallback(
    (shot: ScreenshotGalleryItem) => {
      const idx = runScreenshots.findIndex((item) => item.evidenceId === shot.evidenceId);
      setLightboxIndex(idx >= 0 ? idx : 0);
    },
    [runScreenshots]
  );

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  useEffect(() => {
    if (!overview) {
      return;
    }
    const hash = window.location.hash;
    if (hash.startsWith("#/runs/")) {
      const runId = decodeURIComponent(hash.slice("#/runs/".length));
      if (runId && selectedRun?.report.run.run_id !== runId) {
        void openRun(runId);
      }
    } else if (hash.startsWith("#/traces/")) {
      const traceId = decodeURIComponent(hash.slice("#/traces/".length));
      if (traceId && selectedTrace?.trace_report.trace_id !== traceId) {
        void openTrace(traceId);
      }
    }
  }, [overview, openRun, openTrace, selectedRun, selectedTrace]);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <ShieldCheck size={22} className="brand-icon" />
          <div>
            <div className="brand-title">QAMesh Observability</div>
            <div className="brand-sub">
              {overview
                ? `${overview.project_name} · ${overview.environment} · v${overview.qamesh_version}`
                : "Unified Hybrid Quality Engineering"}
            </div>
          </div>
        </div>
        <div className="topbar-actions">
          {overview && overview.runs.length >= 2 && (
            <button
              type="button"
              className="ghost-btn"
              onClick={() => {
                setSelectedRun(null);
                setSelectedEvent(null);
                setCompareMode((prev) => !prev);
              }}
            >
              <ArrowLeftRight size={14} /> {compareMode ? "Overview" : "Compare Runs"}
            </button>
          )}
          <span className={`pill mono ${dataMode === "static" ? "amber" : "emerald"}`}>
            <Terminal size={12} /> {dataMode === "static" ? "STATIC EXPORT" : "LIVE SERVER"}
          </span>
          {dataMode === "live" && (
            <button className="ghost-btn" onClick={() => void loadInitial()} disabled={loading}>
              <RefreshCw size={14} /> Refresh
            </button>
          )}
        </div>
      </header>

      {error && (
        <div className="banner-error stack-tight">
          <div>
            <strong>Error loading QAMesh data:</strong> {error}
          </div>
          {error.includes("401") && (
            <form
              className="filters-row"
              onSubmit={(e) => {
                e.preventDefault();
                dashboardClient.setAuthToken(tokenInput);
                void loadInitial();
              }}
            >
              <input
                type="password"
                placeholder="Enter dashboard Bearer token..."
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
              />
              <button className="ghost-btn" type="submit">
                Authenticate
              </button>
            </form>
          )}
        </div>
      )}

      {loading && !overview ? (
        <main className="main-single">
          <div className="panel">Loading QAMesh runs and quality trends...</div>
        </main>
      ) : overview && compareMode && !selectedRun ? (
        <main className="main-single">
          <Suspense fallback={<div className="panel muted">Loading run comparison view...</div>}>
            <RunCompareView
              runs={overview.runs}
              onOpenRunEvent={(runId, eventId) => void openRun(runId, eventId)}
              onBack={backToTrends}
            />
          </Suspense>
        </main>
      ) : overview && selectedRun ? (
        <main className="main-split">
          <div className="main-primary">
            <Suspense fallback={<div className="panel muted">Loading run timeline...</div>}>
              <RunTimelineView
                  key={`${selectedRun.report.run.run_id}:${selectedRun.focus_event_id ?? ""}`}
                detail={selectedRun}
                selectedEventId={selectedEvent?.event_id ?? null}
                onSelectEvent={setSelectedEvent}
                  onLoadEventPage={dataMode === "live" ? loadRunEventPage : undefined}
                onSelectTrace={(tid) => void openTrace(tid)}
                onOpenShot={openShotInLightbox}
                onBack={backToTrends}
              />
            </Suspense>
          </div>
          <Suspense fallback={<aside className="panel inspector-panel muted">Loading inspector...</aside>}>
            <InspectorPanel
              runDetail={selectedRun}
              event={selectedEvent}
              traceDetail={selectedTrace}
              evidenceExcerpts={selectedRun.evidence_excerpts}
              evidenceUrls={selectedRun.evidence_urls}
              onSelectSpanEvent={(runId, eventId) => void openRun(runId, eventId)}
              onOpenShot={openShotInLightbox}
            />
          </Suspense>
        </main>
      ) : overview ? (
        <main className="main-single">
          <Suspense fallback={<div className="panel muted">Loading trends dashboard...</div>}>
            <TrendsView
              overview={overview}
              onSelectRun={(rid) => void openRun(rid)}
              onSelectTrace={(tid) => void openTrace(tid)}
            />
          </Suspense>
        </main>
      ) : null}

      {lightboxIndex !== null && runScreenshots.length > 0 && (
        <Suspense fallback={null}>
          <LightboxModal
            items={runScreenshots}
            activeIndex={lightboxIndex}
            onClose={() => setLightboxIndex(null)}
            onStep={(idx) => setLightboxIndex(idx)}
          />
        </Suspense>
      )}
    </div>
  );
}

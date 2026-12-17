import type { DashboardOverview, RunDetailPayload, TraceDetailPayload } from "./types";

export type DataSourceMode = "live" | "static";

async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status} fetching ${url}`);
  }
  return (await response.json()) as T;
}

export class DashboardClient {
  private mode: DataSourceMode | null = null;

  async loadOverview(limit = 50): Promise<{ mode: DataSourceMode; data: DashboardOverview }> {
    if (this.mode === "static") {
      const data = await fetchJson<DashboardOverview>("./data/manifest.json");
      return { mode: "static", data };
    }

    try {
      const data = await fetchJson<DashboardOverview>(`/api/overview?limit=${limit}`);
      this.mode = "live";
      return { mode: "live", data };
    } catch (liveErr) {
      try {
        const data = await fetchJson<DashboardOverview>("./data/manifest.json");
        this.mode = "static";
        return { mode: "static", data };
      } catch {
        throw liveErr;
      }
    }
  }

  async loadRunDetail(runId: string): Promise<RunDetailPayload> {
    if (this.mode === "static") {
      return fetchJson<RunDetailPayload>(`./data/runs/${encodeURIComponent(runId)}.json`);
    }
    return fetchJson<RunDetailPayload>(`/api/runs/${encodeURIComponent(runId)}`);
  }

  async loadTraceDetail(traceId: string): Promise<TraceDetailPayload> {
    if (this.mode === "static") {
      return fetchJson<TraceDetailPayload>(`./data/traces/${encodeURIComponent(traceId)}.json`);
    }
    return fetchJson<TraceDetailPayload>(`/api/traces/${encodeURIComponent(traceId)}`);
  }
}

export const dashboardClient = new DashboardClient();

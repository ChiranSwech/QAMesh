import type { DashboardOverview, RunDetailPayload, TraceDetailPayload } from "./types";

export type DataSourceMode = "live" | "static";

const AUTH_TOKEN_KEY = "qamesh_auth_token";

function readInitialAuthToken(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  const hash = window.location.hash;
  if (hash.includes("token=")) {
    const match = hash.match(/(?:^|[#&?])token=([^&]+)/);
    if (match && match[1]) {
      const tok = decodeURIComponent(match[1]);
      try {
        window.sessionStorage.setItem(AUTH_TOKEN_KEY, tok);
        window.history.replaceState(null, "", window.location.pathname + window.location.search);
      } catch {
        // ignore storage errors
      }
      return tok;
    }
  }
  try {
    return window.sessionStorage.getItem(AUTH_TOKEN_KEY);
  } catch {
    return null;
  }
}

async function fetchJson<T>(url: string, token: string | null): Promise<T> {
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const response = await fetch(url, { cache: "no-store", headers });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status} fetching ${url}`);
  }
  return (await response.json()) as T;
}

export class DashboardClient {
  private mode: DataSourceMode | null = null;
  private token: string | null = readInitialAuthToken();

  setAuthToken(token: string | null): void {
    this.token = token && token.trim() ? token.trim() : null;
    if (typeof window !== "undefined") {
      try {
        if (this.token) {
          window.sessionStorage.setItem(AUTH_TOKEN_KEY, this.token);
        } else {
          window.sessionStorage.removeItem(AUTH_TOKEN_KEY);
        }
      } catch {
        // ignore storage errors
      }
    }
  }

  getAuthToken(): string | null {
    return this.token;
  }

  async loadOverview(limit = 50): Promise<{ mode: DataSourceMode; data: DashboardOverview }> {
    if (this.mode === "static") {
      const data = await fetchJson<DashboardOverview>("./data/manifest.json", null);
      return { mode: "static", data };
    }

    try {
      const data = await fetchJson<DashboardOverview>(
        `/api/overview?limit=${limit}`,
        this.token
      );
      this.mode = "live";
      return { mode: "live", data };
    } catch (liveErr) {
      try {
        const data = await fetchJson<DashboardOverview>("./data/manifest.json", null);
        this.mode = "static";
        return { mode: "static", data };
      } catch {
        throw liveErr;
      }
    }
  }

  async loadRunDetail(runId: string): Promise<RunDetailPayload> {
    if (this.mode === "static") {
      return fetchJson<RunDetailPayload>(`./data/runs/${encodeURIComponent(runId)}.json`, null);
    }
    return fetchJson<RunDetailPayload>(`/api/runs/${encodeURIComponent(runId)}`, this.token);
  }

  async loadTraceDetail(traceId: string): Promise<TraceDetailPayload> {
    if (this.mode === "static") {
      return fetchJson<TraceDetailPayload>(
        `./data/traces/${encodeURIComponent(traceId)}.json`,
        null
      );
    }
    return fetchJson<TraceDetailPayload>(`/api/traces/${encodeURIComponent(traceId)}`, this.token);
  }
}

export const dashboardClient = new DashboardClient();

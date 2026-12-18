import type {
  EvalRecordItem,
  EventSchemaV1,
  ExplorationTracePayload,
  HealingProposalItem,
  HttpExchangeItem,
  RunDetailPayload,
  ScreenshotGalleryItem,
} from "../api/types";

export interface EventHttpEntry {
  event: EventSchemaV1;
  exchange: HttpExchangeItem;
}

export interface A11yAuditEntry {
  event: EventSchemaV1;
  audit: {
    scanner?: string;
    violations?: Array<{
      id?: string;
      impact?: string;
      help?: string;
      description?: string;
      nodes?: Array<{ target?: string[] }>;
    }>;
    geometry?: {
      issues?: Array<{ check?: string; message?: string; element?: string }>;
    };
    issues?: Array<{ check?: string; message?: string; element?: string }>;
  };
}

export interface EvalEntry {
  event: EventSchemaV1;
  record: EvalRecordItem;
}

export interface K6Entry {
  event: EventSchemaV1;
  summary: Record<string, unknown> | null;
  timeseries: Record<string, unknown> | null;
}

export interface ExploreEntry {
  event: EventSchemaV1;
  trace: ExplorationTracePayload | null;
  proposals: HealingProposalItem[];
  draftContent: { path: string; content: string } | null;
}

export interface DeviceMatrixEntry {
  name: string;
  info: Record<string, unknown>;
  events: EventSchemaV1[];
  screenshots: ScreenshotGalleryItem[];
}

export interface RunComparisonDelta {
  testKey: string;
  eventA: EventSchemaV1;
  eventB: EventSchemaV1;
  durationAMs: number;
  durationBMs: number;
  diffMs: number;
}

export interface RunComparisonResult {
  runAId: string;
  runBId: string;
  regressions: Array<{ eventA: EventSchemaV1; eventB: EventSchemaV1 }>;
  fixes: Array<{ eventA: EventSchemaV1; eventB: EventSchemaV1 }>;
  added: EventSchemaV1[];
  removed: EventSchemaV1[];
  deltas: RunComparisonDelta[];
}

function tryParseJson(raw: string | null | undefined): unknown {
  if (!raw || typeof raw !== "string") {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) {
    return null;
  }
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return null;
  }
}

export function buildCurlCommand(ex: HttpExchangeItem): string {
  const method = String(ex.method || "GET").toUpperCase();
  const safeUrl = String(ex.url || "").replace(/'/g, "'\\''");
  const lines = [`curl -X ${method} '${safeUrl}'`];
  const headers = ex.request_headers ?? {};
  for (const [key, val] of Object.entries(headers)) {
    const lk = key.toLowerCase();
    if (lk === "host" || lk === "content-length") {
      continue;
    }
    const escaped = String(val).replace(/'/g, "'\\''");
    lines.push(`  -H '${key}: ${escaped}'`);
  }
  if (ex.request_body !== undefined && ex.request_body !== null) {
    const body =
      typeof ex.request_body === "string" ? ex.request_body : JSON.stringify(ex.request_body);
    if (body) {
      lines.push(`  --data '${body.replace(/'/g, "'\\''")}'`);
    }
  }
  return lines.join(" \\\n");
}

export function extractEventHttpExchanges(
  detail: RunDetailPayload,
  ev: EventSchemaV1
): HttpExchangeItem[] {
  const items: HttpExchangeItem[] = [];
  for (const ref of ev.evidence) {
    const parsed = tryParseJson(detail.evidence_excerpts[ref.evidence_id]?.excerpt);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      continue;
    }
    const obj = parsed as Record<string, unknown>;
    if (ref.kind === "network" && Array.isArray(obj.requests)) {
      for (const req of obj.requests) {
        if (req && typeof req === "object") {
          items.push(req as HttpExchangeItem);
        }
      }
    } else if ((ref.kind === "network" || ref.kind === "report") && typeof obj.url === "string") {
      items.push(obj as unknown as HttpExchangeItem);
    }
  }
  return items;
}

export function parseA11yPayloads(
  detail: RunDetailPayload,
  ev: EventSchemaV1
): A11yAuditEntry["audit"][] {
  const audits: A11yAuditEntry["audit"][] = [];
  for (const ref of ev.evidence) {
    if (ref.kind !== "accessibility_tree" && ref.kind !== "report") {
      continue;
    }
    const parsed = tryParseJson(detail.evidence_excerpts[ref.evidence_id]?.excerpt);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      continue;
    }
    const obj = parsed as Record<string, unknown>;
    if (Array.isArray(obj.violations) || obj.geometry || obj.scanner) {
      audits.push(obj as A11yAuditEntry["audit"]);
    }
  }
  return audits;
}

export function parseK6Summary(
  detail: RunDetailPayload,
  ev: EventSchemaV1
): { summary: Record<string, unknown> | null; timeseries: Record<string, unknown> | null } | null {
  if (ev.engine_name !== "k6" && ev.layer !== "performance") {
    return null;
  }
  let summary: Record<string, unknown> | null = null;
  let timeseries: Record<string, unknown> | null = null;
  for (const ref of ev.evidence) {
    const parsed = tryParseJson(detail.evidence_excerpts[ref.evidence_id]?.excerpt);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      continue;
    }
    const obj = parsed as Record<string, unknown>;
    if (obj.metrics) {
      summary = obj;
    } else if (typeof obj.point_count === "number") {
      timeseries = obj;
    }
  }
  return { summary, timeseries };
}

export function parseEvalRecords(detail: RunDetailPayload, ev: EventSchemaV1): EvalRecordItem[] {
  const recs: EvalRecordItem[] = [];
  for (const ref of ev.evidence) {
    if (ref.kind !== "report") {
      continue;
    }
    const parsed = tryParseJson(detail.evidence_excerpts[ref.evidence_id]?.excerpt);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      continue;
    }
    const obj = parsed as Record<string, unknown>;
    if (typeof obj.framework === "string" && typeof obj.overall_score === "number") {
      recs.push({
        ...(obj as unknown as EvalRecordItem),
        evaluation_mode:
          typeof ev.metadata.execution_mode === "string"
            ? ev.metadata.execution_mode
            : (obj.evaluation_mode as string | undefined),
      });
    }
  }
  return recs;
}

export function parseExploreData(
  detail: RunDetailPayload,
  ev: EventSchemaV1
): Omit<ExploreEntry, "event"> | null {
  if (ev.layer !== "exploratory" && ev.engine_name !== "explore") {
    return null;
  }
  let trace: ExplorationTracePayload | null = null;
  let draftContent: { path: string; content: string } | null = null;

  for (const ref of ev.evidence) {
    const excerpt = detail.evidence_excerpts[ref.evidence_id]?.excerpt;
    const parsed = tryParseJson(excerpt);
    if (
      ref.kind === "report" &&
      parsed &&
      typeof parsed === "object" &&
      !Array.isArray(parsed) &&
      ("exploration_id" in parsed || "steps" in parsed)
    ) {
      trace = parsed as ExplorationTracePayload;
    } else if (ref.kind === "artifact" && excerpt) {
      draftContent = { path: ref.path, content: excerpt };
    }
  }

  const metaProposals = Array.isArray(ev.metadata.healing_proposals)
    ? (ev.metadata.healing_proposals as HealingProposalItem[])
    : [];
  const detailProposals =
    ev.error && Array.isArray(ev.error.details.healing_proposals)
      ? (ev.error.details.healing_proposals as HealingProposalItem[])
      : [];
  const proposals = metaProposals.length > 0 ? metaProposals : detailProposals;

  return { trace, proposals, draftContent };
}

export function collectRunScreenshots(detail: RunDetailPayload): ScreenshotGalleryItem[] {
  const shots: ScreenshotGalleryItem[] = [];
  const seen = new Set<string>();
  for (const ev of detail.events) {
    for (const ref of ev.evidence) {
      const url = detail.evidence_urls[ref.evidence_id];
      const isImage = ref.kind === "screenshot" || ref.media_type.startsWith("image/");
      if (!isImage || !url || seen.has(ref.evidence_id)) {
        continue;
      }
      seen.add(ref.evidence_id);
      shots.push({
        evidenceId: ref.evidence_id,
        url,
        title: `${ev.test_case} · ${ref.description ?? ref.path}`,
        sha256: ref.sha256,
        integrityVerified: detail.evidence_excerpts[ref.evidence_id]?.integrity_verified ?? null,
      });
    }
  }
  return shots;
}

export function collectDeviceMatrix(detail: RunDetailPayload): DeviceMatrixEntry[] {
  const byName = new Map<string, DeviceMatrixEntry>();
  for (const ev of detail.events) {
    const di = ev.device_info;
    const rawName = di.profile_name ?? di.browser ?? "";
    const devName = typeof rawName === "string" ? rawName.trim() : "";
    if (!devName) {
      continue;
    }
    let entry = byName.get(devName);
    if (!entry) {
      entry = { name: devName, info: di, events: [], screenshots: [] };
      byName.set(devName, entry);
    }
    entry.events.push(ev);
    for (const ref of ev.evidence) {
      const url = detail.evidence_urls[ref.evidence_id];
      const isImage = ref.kind === "screenshot" || ref.media_type.startsWith("image/");
      if (isImage && url) {
        entry.screenshots.push({
          evidenceId: ref.evidence_id,
          url,
          title: `${devName} · ${ev.test_case}`,
          sha256: ref.sha256,
          integrityVerified: detail.evidence_excerpts[ref.evidence_id]?.integrity_verified ?? null,
        });
      }
    }
  }
  return [...byName.values()];
}

export function computeRunDiff(
  detailA: RunDetailPayload,
  detailB: RunDetailPayload
): RunComparisonResult {
  const indexEvents = (events: EventSchemaV1[]): Map<string, EventSchemaV1> => {
    const out = new Map<string, EventSchemaV1>();
    const counts = new Map<string, number>();
    for (const ev of events) {
      const base = `${ev.engine_name}::${ev.layer}::${ev.suite_name}::${ev.test_case}`;
      const seen = counts.get(base) ?? 0;
      counts.set(base, seen + 1);
      const uniqueKey = seen === 0 ? base : `${base}#${seen + 1}`;
      out.set(uniqueKey, ev);
    }
    return out;
  };

  const mapA = indexEvents(detailA.events);
  const mapB = indexEvents(detailB.events);

  const regressions: Array<{ eventA: EventSchemaV1; eventB: EventSchemaV1 }> = [];
  const fixes: Array<{ eventA: EventSchemaV1; eventB: EventSchemaV1 }> = [];
  const added: EventSchemaV1[] = [];
  const removed: EventSchemaV1[] = [];
  const deltas: RunComparisonDelta[] = [];

  for (const [key, evB] of mapB.entries()) {
    const evA = mapA.get(key);
    if (!evA) {
      added.push(evB);
      continue;
    }
    const badA = evA.status === "failed" || evA.status === "error";
    const badB = evB.status === "failed" || evB.status === "error";
    if (!badA && badB) {
      regressions.push({ eventA: evA, eventB: evB });
    } else if (badA && !badB) {
      fixes.push({ eventA: evA, eventB: evB });
    }
    const dA = Number(evA.duration_ms ?? 0);
    const dB = Number(evB.duration_ms ?? 0);
    deltas.push({
      testKey: key,
      eventA: evA,
      eventB: evB,
      durationAMs: dA,
      durationBMs: dB,
      diffMs: dB - dA,
    });
  }

  for (const [key, evA] of mapA.entries()) {
    if (!mapB.has(key)) {
      removed.push(evA);
    }
  }

  deltas.sort((a, b) => Math.abs(b.diffMs) - Math.abs(a.diffMs));

  return {
    runAId: detailA.report.run.run_id,
    runBId: detailB.report.run.run_id,
    regressions,
    fixes,
    added,
    removed,
    deltas,
  };
}

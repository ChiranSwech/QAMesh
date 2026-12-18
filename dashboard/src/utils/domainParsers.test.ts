import { describe, expect, it } from "vitest";
import type { EventSchemaV1, RunDetailPayload } from "../api/types";
import {
  buildCurlCommand,
  collectDeviceMatrix,
  collectRunScreenshots,
  computeRunDiff,
  extractEventHttpExchanges,
  parseA11yPayloads,
  parseEvalRecords,
  parseExploreData,
} from "./domainParsers";

function _makeEvent(overrides: Partial<EventSchemaV1>): EventSchemaV1 {
  return {
    schema_version: "1.0.0",
    event_id: "ev_default",
    run_id: "run_1",
    trace_id: "a".repeat(32),
    span_id: "1".repeat(16),
    parent_span_id: null,
    engine_name: "api",
    layer: "api",
    suite_name: "default",
    test_case: "health_check",
    status: "passed",
    started_at: "2026-06-01T00:00:00.000Z",
    ended_at: "2026-06-01T00:00:00.100Z",
    duration_ms: 100,
    environment: "test",
    device_info: {},
    metrics: {},
    evidence: [],
    error: null,
    error_fingerprint: null,
    tags: [],
    metadata: {},
    ...overrides,
  };
}

describe("domainParsers and run comparison", () => {
  it("builds valid cURL commands and parses HTTP exchanges cleanly", () => {
    const ev = _makeEvent({
      event_id: "ev_http",
      evidence: [
        {
          evidence_id: "net_1",
          kind: "network",
          path: "artifacts/net.json",
          media_type: "application/json",
          sha256: null,
          description: null,
          metadata: {},
        },
      ],
    });
    const detail: RunDetailPayload = {
      report: {
        schema_version: "1.0.0",
        run: {
          schema_version: "1.0.0",
          run_id: "run_1",
          project_name: "p",
          environment: "test",
          engines: ["api"],
          status: "passed",
          trace_id: "a".repeat(32),
          started_at: "2026-06-01T00:00:00Z",
          ended_at: "2026-06-01T00:00:01Z",
          duration_ms: 1000,
          total_events: 1,
          passed_events: 1,
          failed_events: 0,
          skipped_events: 0,
          error_events: 0,
          metadata: {},
        },
        layers: [],
        failure_clusters: [],
        spans: [],
        evidence_count: 1,
        evidence_by_kind: { network: 1 },
      },
      events: [ev],
      evidence_excerpts: {
        net_1: {
          evidence_id: "net_1",
          kind: "network",
          path: "artifacts/net.json",
          media_type: "application/json",
          exists: true,
          size_bytes: 120,
          sha256: null,
          excerpt: JSON.stringify({
            method: "POST",
            url: "https://api.example.com/v1/items",
            status_code: 201,
            request_headers: { "X-Custom": "abc", Host: "ignored" },
            request_body: { name: "widget" },
          }),
        },
      },
      evidence_urls: {},
    };

    const items = extractEventHttpExchanges(detail, ev);
    expect(items).toHaveLength(1);
    const curl = buildCurlCommand(items[0]);
    expect(curl).toContain("curl -X POST 'https://api.example.com/v1/items'");
    expect(curl).toContain("-H 'X-Custom: abc'");
    expect(curl).not.toContain("Host:");
    expect(curl).toContain("--data '{\"name\":\"widget\"}'");
  });

  it("parses accessibility, evals, explore healing, devices, and screenshots", () => {
    const evA11y = _makeEvent({
      event_id: "ev_a11y",
      engine_name: "accessibility",
      layer: "accessibility",
      device_info: { profile_name: "mobile_portrait", viewport_width: 390, viewport_height: 844 },
      evidence: [
        {
          evidence_id: "a11y_1",
          kind: "accessibility_tree",
          path: "a11y.json",
          media_type: "application/json",
          sha256: null,
          description: null,
          metadata: {},
        },
        {
          evidence_id: "shot_1",
          kind: "screenshot",
          path: "shot.png",
          media_type: "image/png",
          sha256: "b".repeat(64),
          description: "audit",
          metadata: {},
        },
      ],
    });
    const evEval = _makeEvent({
      event_id: "ev_eval",
      engine_name: "evals",
      layer: "ai_eval",
      metadata: { execution_mode: "deterministic" },
      evidence: [
        {
          evidence_id: "eval_1",
          kind: "report",
          path: "eval.json",
          media_type: "application/json",
          sha256: null,
          description: null,
          metadata: {},
        },
      ],
    });
    const evExp = _makeEvent({
      event_id: "ev_exp",
      engine_name: "explore",
      layer: "exploratory",
      status: "failed",
      metadata: {
        healing_proposals: [
          {
            original_selector: "#old",
            proposed_selector: "#new",
            confidence: 0.91,
            status: "pending_approval",
          },
        ],
      },
    });

    const detail: RunDetailPayload = {
      report: {
        schema_version: "1.0.0",
        run: {
          schema_version: "1.0.0",
          run_id: "run_1",
          project_name: "p",
          environment: "test",
          engines: ["accessibility", "evals", "explore"],
          status: "failed",
          trace_id: "a".repeat(32),
          started_at: "2026-06-01T00:00:00Z",
          ended_at: "2026-06-01T00:00:01Z",
          duration_ms: 1000,
          total_events: 3,
          passed_events: 2,
          failed_events: 1,
          skipped_events: 0,
          error_events: 0,
          metadata: {},
        },
        layers: [],
        failure_clusters: [],
        spans: [],
        evidence_count: 3,
        evidence_by_kind: {},
      },
      events: [evA11y, evEval, evExp],
      evidence_excerpts: {
        a11y_1: {
          evidence_id: "a11y_1",
          kind: "accessibility_tree",
          path: "a11y.json",
          media_type: "application/json",
          exists: true,
          size_bytes: 50,
          sha256: null,
          excerpt: JSON.stringify({ scanner: "qamesh-builtin-wcag", violations: [] }),
        },
        eval_1: {
          evidence_id: "eval_1",
          kind: "report",
          path: "eval.json",
          media_type: "application/json",
          exists: true,
          size_bytes: 60,
          sha256: null,
          excerpt: JSON.stringify({
            framework: "deterministic",
            case_name: "rag_check",
            overall_score: 0.9,
            passed: true,
          }),
        },
        shot_1: {
          evidence_id: "shot_1",
          kind: "screenshot",
          path: "shot.png",
          media_type: "image/png",
          exists: true,
          size_bytes: 10,
          sha256: "b".repeat(64),
          integrity_verified: true,
          excerpt: null,
        },
      },
      evidence_urls: { shot_1: "/api/evidence/shot_1" },
    };

    expect(parseA11yPayloads(detail, evA11y)[0].scanner).toBe("qamesh-builtin-wcag");
    expect(parseEvalRecords(detail, evEval)[0].evaluation_mode).toBe("deterministic");
    expect(parseExploreData(detail, evExp)?.proposals[0].proposed_selector).toBe("#new");
    expect(collectDeviceMatrix(detail)).toHaveLength(1);
    expect(collectRunScreenshots(detail)[0].integrityVerified).toBe(true);
  });

  it("computes regressions, fixes, and sorted duration deltas across runs", () => {
    const baseRun = {
      schema_version: "1.0.0",
      project_name: "p",
      environment: "test",
      engines: ["api"],
      trace_id: "a".repeat(32),
      started_at: "2026-06-01T00:00:00Z",
      ended_at: "2026-06-01T00:00:01Z",
      duration_ms: 1000,
      total_events: 2,
      passed_events: 1,
      failed_events: 1,
      skipped_events: 0,
      error_events: 0,
      metadata: {},
    };
    const detailA: RunDetailPayload = {
      report: {
        schema_version: "1.0.0",
        run: { ...baseRun, run_id: "run_a", status: "failed" },
        layers: [],
        failure_clusters: [],
        spans: [],
        evidence_count: 0,
        evidence_by_kind: {},
      },
      events: [
        _makeEvent({ run_id: "run_a", event_id: "a1", test_case: "t1", status: "passed", duration_ms: 100 }),
        _makeEvent({ run_id: "run_a", event_id: "a2", test_case: "t2", status: "failed", duration_ms: 200 }),
      ],
      evidence_excerpts: {},
      evidence_urls: {},
    };
    const detailB: RunDetailPayload = {
      report: {
        schema_version: "1.0.0",
        run: { ...baseRun, run_id: "run_b", status: "failed" },
        layers: [],
        failure_clusters: [],
        spans: [],
        evidence_count: 0,
        evidence_by_kind: {},
      },
      events: [
        _makeEvent({ run_id: "run_b", event_id: "b1", test_case: "t1", status: "failed", duration_ms: 350 }),
        _makeEvent({ run_id: "run_b", event_id: "b2", test_case: "t2", status: "passed", duration_ms: 180 }),
        _makeEvent({ run_id: "run_b", event_id: "b3", test_case: "t3", status: "passed", duration_ms: 40 }),
      ],
      evidence_excerpts: {},
      evidence_urls: {},
    };

    const diff = computeRunDiff(detailA, detailB);
    expect(diff.regressions).toHaveLength(1);
    expect(diff.regressions[0].eventB.test_case).toBe("t1");
    expect(diff.fixes).toHaveLength(1);
    expect(diff.fixes[0].eventB.test_case).toBe("t2");
    expect(diff.added.map((e) => e.test_case)).toEqual(["t3"]);
    expect(diff.deltas[0].diffMs).toBe(250);
  });

  it("disambiguates parameterized duplicate test_case keys in computeRunDiff", () => {
    const baseRun = {
      schema_version: "1.0.0",
      project_name: "p",
      environment: "test",
      engines: ["api"],
      trace_id: "a".repeat(32),
      started_at: "2026-06-01T00:00:00Z",
      ended_at: "2026-06-01T00:00:01Z",
      duration_ms: 1000,
      total_events: 2,
      passed_events: 2,
      failed_events: 0,
      skipped_events: 0,
      error_events: 0,
      metadata: {},
    };
    const detailA: RunDetailPayload = {
      report: {
        schema_version: "1.0.0",
        run: { ...baseRun, run_id: "dup_a", status: "passed" },
        layers: [],
        failure_clusters: [],
        spans: [],
        evidence_count: 0,
        evidence_by_kind: {},
      },
      events: [
        _makeEvent({ run_id: "dup_a", event_id: "da1", test_case: "param_case", status: "passed", duration_ms: 10 }),
        _makeEvent({ run_id: "dup_a", event_id: "da2", test_case: "param_case", status: "passed", duration_ms: 20 }),
      ],
      evidence_excerpts: {},
      evidence_urls: {},
    };
    const detailB: RunDetailPayload = {
      report: {
        schema_version: "1.0.0",
        run: { ...baseRun, run_id: "dup_b", status: "failed", passed_events: 1, failed_events: 1 },
        layers: [],
        failure_clusters: [],
        spans: [],
        evidence_count: 0,
        evidence_by_kind: {},
      },
      events: [
        _makeEvent({ run_id: "dup_b", event_id: "db1", test_case: "param_case", status: "failed", duration_ms: 30 }),
        _makeEvent({ run_id: "dup_b", event_id: "db2", test_case: "param_case", status: "passed", duration_ms: 25 }),
      ],
      evidence_excerpts: {},
      evidence_urls: {},
    };

    const diff = computeRunDiff(detailA, detailB);
    expect(diff.deltas).toHaveLength(2);
    expect(diff.regressions).toHaveLength(1);
    expect(diff.regressions[0].eventB.event_id).toBe("db1");
  });
});

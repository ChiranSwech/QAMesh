import { describe, expect, it } from "vitest";
import type { EventSchemaV1, QualityTrends } from "../api/types";
import {
  buildLayerBreakdownOption,
  buildTimelineChartOption,
  buildTrendsChartOption,
  computeTimelineItems,
  formatDuration,
  statusColor,
} from "./chartData";

describe("chartData utilities", () => {
  it("formats durations and status colors cleanly", () => {
    expect(formatDuration(5.25)).toBe("5.25 ms");
    expect(formatDuration(450)).toBe("450 ms");
    expect(formatDuration(2450)).toBe("2.45 s");
    expect(statusColor("passed")).toBe("#10b981");
    expect(statusColor("failed")).toBe("#f43f5e");
    expect(statusColor("error")).toBe("#f59e0b");
  });

  it("computes chronological trends and layer breakdown options", () => {
    const trends: QualityTrends = {
      window_size: 10,
      total_runs: 2,
      overall_pass_rate: 0.75,
      average_duration_ms: 150,
      recent_runs: [
        {
          run_id: "run_newer_0002",
          status: "passed",
          started_at: "2026-03-01T10:05:00Z",
          duration_ms: 100,
          total_events: 2,
          passed_events: 2,
          failed_events: 0,
          error_events: 0,
          pass_rate: 1.0,
        },
        {
          run_id: "run_older_0001",
          status: "failed",
          started_at: "2026-03-01T10:00:00Z",
          duration_ms: 200,
          total_events: 2,
          passed_events: 1,
          failed_events: 1,
          error_events: 0,
          pass_rate: 0.5,
        },
      ],
      layer_pass_rates: { api: 0.5, web: 1.0 },
      top_failure_fingerprints: [],
    };

    const opt = buildTrendsChartOption(trends);
    const xAxis = opt.xAxis as { data: string[] };
    expect(xAxis.data).toEqual(["run_olde", "run_newe"]);

    const layerOpt = buildLayerBreakdownOption(trends.layer_pass_rates);
    const yAxis = layerOpt.yAxis as { data: string[] };
    expect(yAxis.data).toEqual(["API", "WEB"]);
  });

  it("computes timeline waterfall offsets and chart series", () => {
    const events: EventSchemaV1[] = [
      {
        schema_version: "1.0.0",
        event_id: "ev1",
        run_id: "r1",
        trace_id: "a".repeat(32),
        span_id: "1".repeat(16),
        parent_span_id: null,
        engine_name: "api",
        layer: "api",
        suite_name: "suite",
        test_case: "test_health",
        status: "passed",
        started_at: "2026-03-01T10:00:00.000Z",
        ended_at: "2026-03-01T10:00:00.050Z",
        duration_ms: 50,
        environment: "test",
        device_info: {},
        metrics: {},
        evidence: [],
        error: null,
        error_fingerprint: null,
        tags: [],
        metadata: {},
      },
      {
        schema_version: "1.0.0",
        event_id: "ev2",
        run_id: "r1",
        trace_id: "a".repeat(32),
        span_id: "2".repeat(16),
        parent_span_id: null,
        engine_name: "playwright",
        layer: "web",
        suite_name: "suite",
        test_case: "home_smoke",
        status: "failed",
        started_at: "2026-03-01T10:00:00.120Z",
        ended_at: "2026-03-01T10:00:00.320Z",
        duration_ms: 200,
        environment: "test",
        device_info: {},
        metrics: {},
        evidence: [],
        error: null,
        error_fingerprint: "deadbeef12345678",
        tags: [],
        metadata: {},
      },
    ];

    const items = computeTimelineItems(events);
    expect(items[0].startOffsetMs).toBe(0);
    expect(items[1].startOffsetMs).toBe(120);
    expect(items[1].durationMs).toBe(200);

    const chart = buildTimelineChartOption(events);
    const series = chart.series as Array<{ data: unknown[] }>;
    expect(series).toHaveLength(2);
    expect(series[1].data).toHaveLength(2);
  });
});

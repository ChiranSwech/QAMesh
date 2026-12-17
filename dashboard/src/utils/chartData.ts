import type { EChartsOption } from "echarts";
import type { EventSchemaV1, EventStatus, QualityTrends, RunStatus } from "../api/types";

export function statusColor(status: EventStatus | RunStatus | string): string {
  switch (status) {
    case "passed":
      return "#10b981";
    case "failed":
      return "#f43f5e";
    case "error":
    case "interrupted":
      return "#f59e0b";
    case "skipped":
      return "#64748b";
    case "warn":
      return "#eab308";
    default:
      return "#6366f1";
  }
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) {
    return "0 ms";
  }
  if (ms < 1000) {
    return `${ms.toFixed(ms < 10 ? 2 : 0)} ms`;
  }
  return `${(ms / 1000).toFixed(2)} s`;
}

export function buildTrendsChartOption(trends: QualityTrends): EChartsOption {
  const chronological = [...trends.recent_runs].reverse();
  const labels = chronological.map((r) => r.run_id.slice(0, 8));
  const passed = chronological.map((r) => ({ value: r.passed_events, runId: r.run_id }));
  const failed = chronological.map((r) => ({ value: r.failed_events, runId: r.run_id }));
  const errored = chronological.map((r) => ({ value: r.error_events, runId: r.run_id }));
  const passRate = chronological.map((r) => ({
    value: Number((r.pass_rate * 100).toFixed(1)),
    runId: r.run_id,
  }));

  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#e2e8f0" },
    },
    legend: {
      data: ["Passed", "Failed", "Error", "Pass Rate %"],
      textStyle: { color: "#94a3b8" },
      top: 0,
    },
    grid: { left: 44, right: 48, top: 38, bottom: 28 },
    xAxis: {
      type: "category",
      data: labels,
      axisLine: { lineStyle: { color: "#334155" } },
      axisLabel: { color: "#94a3b8", fontFamily: "monospace" },
    },
    yAxis: [
      {
        type: "value",
        name: "Events",
        nameTextStyle: { color: "#94a3b8" },
        splitLine: { lineStyle: { color: "#1e293b" } },
        axisLabel: { color: "#94a3b8" },
      },
      {
        type: "value",
        name: "Pass %",
        min: 0,
        max: 100,
        nameTextStyle: { color: "#94a3b8" },
        splitLine: { show: false },
        axisLabel: { color: "#94a3b8", formatter: "{value}%" },
      },
    ],
    series: [
      {
        name: "Passed",
        type: "bar",
        stack: "events",
        itemStyle: { color: "#10b981", borderRadius: [0, 0, 0, 0] },
        data: passed,
      },
      {
        name: "Failed",
        type: "bar",
        stack: "events",
        itemStyle: { color: "#f43f5e" },
        data: failed,
      },
      {
        name: "Error",
        type: "bar",
        stack: "events",
        itemStyle: { color: "#f59e0b" },
        data: errored,
      },
      {
        name: "Pass Rate %",
        type: "line",
        yAxisIndex: 1,
        smooth: true,
        symbolSize: 7,
        itemStyle: { color: "#38bdf8" },
        lineStyle: { width: 2.5, color: "#38bdf8" },
        data: passRate,
      },
    ],
  };
}

export function buildLayerBreakdownOption(layerPassRates: Record<string, number>): EChartsOption {
  const entries = Object.entries(layerPassRates).sort(([a], [b]) => a.localeCompare(b));
  const layers = entries.map(([layer]) => layer.toUpperCase());
  const values = entries.map(([, rate]) => Number((rate * 100).toFixed(1)));

  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#e2e8f0" },
      valueFormatter: (v) => `${v}%`,
    },
    grid: { left: 96, right: 24, top: 16, bottom: 24 },
    xAxis: {
      type: "value",
      min: 0,
      max: 100,
      splitLine: { lineStyle: { color: "#1e293b" } },
      axisLabel: { color: "#94a3b8", formatter: "{value}%" },
    },
    yAxis: {
      type: "category",
      data: layers,
      axisLine: { lineStyle: { color: "#334155" } },
      axisLabel: { color: "#e2e8f0", fontWeight: 600 },
    },
    series: [
      {
        name: "Pass Rate",
        type: "bar",
        barMaxWidth: 22,
        itemStyle: {
          color: "#6366f1",
          borderRadius: [0, 6, 6, 0],
        },
        data: values,
      },
    ],
  };
}

export interface TimelineBarItem {
  eventId: string;
  label: string;
  layer: string;
  engine: string;
  status: EventStatus;
  startOffsetMs: number;
  durationMs: number;
}

export function computeTimelineItems(events: EventSchemaV1[]): TimelineBarItem[] {
  if (events.length === 0) {
    return [];
  }
  const parsedTimes = events.map((ev) => new Date(ev.started_at).getTime());
  const minStart = Math.min(...parsedTimes);

  return events.map((ev, index) => {
    const startMs = parsedTimes[index];
    const rawDuration =
      ev.duration_ms !== null && ev.duration_ms !== undefined
        ? ev.duration_ms
        : Math.max(1, new Date(ev.ended_at).getTime() - startMs);
    return {
      eventId: ev.event_id,
      label: `${ev.layer}/${ev.test_case}`,
      layer: ev.layer,
      engine: ev.engine_name,
      status: ev.status,
      startOffsetMs: Math.max(0, Number((startMs - minStart).toFixed(2))),
      durationMs: Math.max(1, Number(rawDuration.toFixed(2))),
    };
  });
}

export function buildTimelineChartOption(events: EventSchemaV1[]): EChartsOption {
  const items = computeTimelineItems(events);
  const categories = items.map((item) =>
    item.label.length > 42 ? `${item.label.slice(0, 39)}...` : item.label
  );

  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      backgroundColor: "#0f172a",
      borderColor: "#334155",
      textStyle: { color: "#e2e8f0" },
      formatter: (params: unknown) => {
        const arr = Array.isArray(params) ? params : [params];
        const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
        const item = items[idx];
        if (!item) {
          return "";
        }
        return [
          `<strong>${item.label}</strong>`,
          `Engine: ${item.engine} (${item.layer})`,
          `Status: ${item.status.toUpperCase()}`,
          `Start offset: +${formatDuration(item.startOffsetMs)}`,
          `Duration: ${formatDuration(item.durationMs)}`,
        ].join("<br/>");
      },
    },
    grid: { left: 220, right: 24, top: 18, bottom: 28 },
    xAxis: {
      type: "value",
      name: "ms",
      nameTextStyle: { color: "#94a3b8" },
      splitLine: { lineStyle: { color: "#1e293b" } },
      axisLabel: { color: "#94a3b8" },
    },
    yAxis: {
      type: "category",
      inverse: true,
      data: categories,
      axisLine: { lineStyle: { color: "#334155" } },
      axisLabel: { color: "#cbd5e1", fontSize: 11 },
    },
    series: [
      {
        name: "Offset",
        type: "bar",
        stack: "timeline",
        itemStyle: { color: "transparent", borderColor: "transparent" },
        emphasis: { itemStyle: { color: "transparent" } },
        data: items.map((item) => item.startOffsetMs),
      },
      {
        name: "Duration",
        type: "bar",
        stack: "timeline",
        barMaxWidth: 20,
        data: items.map((item) => ({
          value: item.durationMs,
          eventId: item.eventId,
          itemStyle: {
            color: statusColor(item.status),
            borderRadius: 4,
          },
        })),
      },
    ],
  };
}

import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart, PieChart } from "echarts/charts";
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { EChartsOption } from "echarts";

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  CanvasRenderer,
]);

export interface EChartBoxProps {
  option: EChartsOption;
  height?: number;
  onItemClick?: (data: Record<string, unknown>) => void;
}

export function EChartBox({ option, height = 280, onItemClick }: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) {
      return;
    }
    const instance = echarts.init(el);
    chartRef.current = instance;

    const observer = new ResizeObserver(() => {
      instance.resize();
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      instance.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance) {
      return;
    }
    instance.setOption(option as Parameters<echarts.ECharts["setOption"]>[0], {
      notMerge: true,
    });
  }, [option]);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance || !onItemClick) {
      return;
    }
    const handler = (params: unknown) => {
      const p = params as { data?: Record<string, unknown> };
      if (p.data && typeof p.data === "object") {
        onItemClick(p.data);
      }
    };
    instance.on("click", handler);
    return () => {
      instance.off("click", handler);
    };
  }, [onItemClick]);

  return <div ref={containerRef} style={{ width: "100%", height }} />;
}

export default EChartBox;

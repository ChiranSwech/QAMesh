import { lazy, Suspense } from "react";
import type { EChartBoxProps } from "./EChartBox";

const InnerEChartBox = lazy(() => import("./EChartBox"));

export function LazyEChartBox({ height = 280, ...rest }: EChartBoxProps) {
  return (
    <Suspense
      fallback={
        <div
          className="muted"
          style={{
            width: "100%",
            height,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          Loading chart...
        </div>
      }
    >
      <InnerEChartBox height={height} {...rest} />
    </Suspense>
  );
}

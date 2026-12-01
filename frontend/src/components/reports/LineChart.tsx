/**
 * A small line chart drawn as SVG. It uses the current text colour for the line and the border
 * token for gridlines, and it has no animation. The table beside it is the accessible
 * alternative, so the chart itself is only labelled.
 */

import type React from "react";
import { axisTicks, type ChartPoint, linearScale, linePath, niceMax } from "../../lib/chartScale";

/** One point of a {@link LineChart}: a short label and a value, where null means not counted yet. */
export interface LineChartPoint {
  label: string;
  value: number | null;
}

/** Props for {@link LineChart}. */
export interface LineChartProps {
  /** Accessible name of the chart. Screen readers read it instead of the drawing. */
  label: string;
  /** Points in time order. A null value leaves a gap in the line. */
  points: readonly LineChartPoint[];
  /** Shown under the chart when no point has a value. */
  emptyText: string;
}

const WIDTH = 360;
const HEIGHT = 200;
const PAD = { top: 12, right: 12, bottom: 28, left: 36 };

/**
 * Draws a line for a time series with gridlines, a dot per value and three x labels.
 *
 * @param props - Accessible name, points and empty-state text.
 * @returns The chart and its caption.
 */
export const LineChart: React.FC<LineChartProps> = ({ label, points, emptyText }) => {
  const values = points.flatMap((point) => (point.value === null ? [] : [point.value]));
  const top = niceMax(Math.max(0, ...values));
  const x = linearScale([0, Math.max(points.length - 1, 1)], [PAD.left, WIDTH - PAD.right]);
  const y = linearScale([0, top], [HEIGHT - PAD.bottom, PAD.top]);
  const chartPoints: ChartPoint[] = points.map((point, index) => ({
    x: x(index),
    y: point.value === null ? null : y(point.value),
  }));
  const ticks = axisTicks(top);
  const labelIndexes = [
    ...new Set([0, Math.floor((points.length - 1) / 2), points.length - 1]),
  ].filter((index) => index >= 0 && index < points.length);

  return (
    <figure className="m-0">
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        role="img"
        aria-label={label}
        className="h-auto w-full max-w-[480px] text-primary"
      >
        {ticks.map((tick) => (
          <g key={`tick-${tick}`}>
            <line
              x1={PAD.left}
              x2={WIDTH - PAD.right}
              y1={y(tick)}
              y2={y(tick)}
              strokeWidth={1}
              className="stroke-border"
            />
            <text
              x={PAD.left - 6}
              y={y(tick)}
              dominantBaseline="middle"
              textAnchor="end"
              className="fill-muted text-small"
            >
              {tick}
            </text>
          </g>
        ))}
        <path
          d={linePath(chartPoints)}
          fill="none"
          stroke="currentColor"
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        {chartPoints.map((point) =>
          point.y === null ? null : (
            <circle key={`dot-${point.x}`} cx={point.x} cy={point.y} r={2.5} fill="currentColor" />
          ),
        )}
        {labelIndexes.map((index) => {
          const label = points[index]?.label ?? "";
          return (
            <text
              key={`axis-${label}`}
              x={x(index)}
              y={HEIGHT - 8}
              textAnchor={index === 0 ? "start" : index === points.length - 1 ? "end" : "middle"}
              className="fill-muted text-small"
            >
              {label}
            </text>
          );
        })}
      </svg>
      {values.length === 0 && (
        <figcaption className="mt-2 text-small text-muted">{emptyText}</figcaption>
      )}
    </figure>
  );
};

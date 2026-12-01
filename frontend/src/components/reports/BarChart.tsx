/**
 * A horizontal bar chart drawn as SVG, one row per category. Horizontal bars leave room for long
 * category names on a phone. The bars use the current text colour and there is no animation. The
 * table beside the chart is the accessible alternative.
 */

import type React from "react";
import { linearScale, niceMax } from "../../lib/chartScale";

/** One bar of a {@link BarChart}. A null value draws no bar and shows `valueText` instead. */
export interface BarChartBar {
  label: string;
  value: number | null;
  valueText: string;
}

/** Props for {@link BarChart}. */
export interface BarChartProps {
  /** Accessible name of the chart. */
  label: string;
  bars: readonly BarChartBar[];
  /** Shown under the chart when no bar has a value. */
  emptyText: string;
}

const WIDTH = 360;
const ROW = 30;
const LABEL_WIDTH = 120;
const VALUE_WIDTH = 44;

/**
 * Draws one horizontal bar per category, scaled to the largest value.
 *
 * @param props - Accessible name, bars and empty-state text.
 * @returns The chart and its caption.
 */
export const BarChart: React.FC<BarChartProps> = ({ label, bars, emptyText }) => {
  const values = bars.flatMap((bar) => (bar.value === null ? [] : [bar.value]));
  const top = niceMax(Math.max(0, ...values));
  const barArea = WIDTH - LABEL_WIDTH - VALUE_WIDTH;
  const length = linearScale([0, top], [0, barArea]);
  const height = Math.max(bars.length, 1) * ROW;

  return (
    <figure className="m-0">
      <svg
        viewBox={`0 0 ${WIDTH} ${height}`}
        role="img"
        aria-label={label}
        className="h-auto w-full max-w-[480px] text-primary"
      >
        {bars.map((bar, index) => {
          const rowY = index * ROW;
          const barLength = bar.value === null ? 0 : Math.max(length(bar.value), 1);
          return (
            <g key={`bar-${bar.label}`}>
              <text
                x={0}
                y={rowY + ROW / 2}
                dominantBaseline="middle"
                className="fill-text text-small"
              >
                {bar.label}
              </text>
              {bar.value !== null && (
                <rect
                  x={LABEL_WIDTH}
                  y={rowY + 7}
                  width={barLength}
                  height={ROW - 14}
                  rx={3}
                  fill="currentColor"
                />
              )}
              <text
                x={LABEL_WIDTH + barLength + 6}
                y={rowY + ROW / 2}
                dominantBaseline="middle"
                className="fill-muted text-small"
              >
                {bar.valueText}
              </text>
            </g>
          );
        })}
      </svg>
      {bars.length === 0 && (
        <figcaption className="mt-2 text-small text-muted">{emptyText}</figcaption>
      )}
    </figure>
  );
};

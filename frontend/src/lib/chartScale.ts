/**
 * Scale and path helpers for the hand-drawn SVG charts. They hold no state and no rendering, so
 * they can be tested without a DOM.
 */

/** One point of a line: an x position and a value, where null leaves a gap in the line. */
export interface ChartPoint {
  x: number;
  y: number | null;
}

/**
 * Maps a data domain onto a pixel range. A flat domain maps to the middle of the range.
 *
 * @param domain - Smallest and largest data value.
 * @param range - Pixel position for the smallest and largest value.
 * @returns A function from data value to pixel position.
 */
export function linearScale(
  domain: readonly [number, number],
  range: readonly [number, number],
): (value: number) => number {
  const [d0, d1] = domain;
  const [r0, r1] = range;
  if (d1 === d0) {
    return () => (r0 + r1) / 2;
  }
  return (value) => r0 + ((value - d0) / (d1 - d0)) * (r1 - r0);
}

/**
 * Rounds a largest value up to 1, 2 or 5 times a power of ten, so the axis ends on a round number.
 *
 * @param value - The largest value in the data.
 * @returns A round axis maximum of at least 1.
 */
export function niceMax(value: number): number {
  if (!Number.isFinite(value) || value <= 1) {
    return 1;
  }
  const magnitude = 10 ** Math.floor(Math.log10(value));
  for (const factor of [1, 2, 5, 10]) {
    if (factor * magnitude >= value) {
      return factor * magnitude;
    }
  }
  return 10 * magnitude;
}

/**
 * Lists the gridline values for an axis that runs from zero to a nice maximum. The step is the
 * smallest whole step of 1, 2 or 5 times a power of ten that gives at most five intervals.
 *
 * @param top - The axis maximum from `niceMax`.
 * @returns Ascending tick values starting at zero and ending at `top`.
 */
export function axisTicks(top: number): number[] {
  const steps: number[] = [];
  for (let magnitude = 1; magnitude <= 1_000_000; magnitude *= 10) {
    steps.push(magnitude, 2 * magnitude, 5 * magnitude);
  }
  const step = steps.find((candidate) => top % candidate === 0 && top / candidate <= 5) ?? top;
  const ticks: number[] = [];
  for (let value = 0; value <= top; value += step) {
    ticks.push(value);
  }
  return ticks;
}

/**
 * Builds the SVG path data for a line. A null value starts a new segment, so missing days
 * appear as gaps rather than as drops to zero.
 *
 * @param points - Points in drawing order.
 * @returns SVG path data, or an empty string when no point has a value.
 */
export function linePath(points: readonly ChartPoint[]): string {
  const segments: string[] = [];
  let drawing = false;
  for (const point of points) {
    if (point.y === null) {
      drawing = false;
      continue;
    }
    segments.push(`${drawing ? "L" : "M"}${round(point.x)} ${round(point.y)}`);
    drawing = true;
  }
  return segments.join(" ");
}

/**
 * Rounds a coordinate to one decimal place, which keeps the path string short.
 *
 * @param value - Coordinate in SVG units.
 * @returns The rounded coordinate.
 */
function round(value: number): number {
  return Math.round(value * 10) / 10;
}

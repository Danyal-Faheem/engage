/**
 * Pieces shared by the staff and club report screens: the date range presets, stat tiles, the
 * CSV download button and the number formats. Counts that are suppressed show as "Hidden".
 */

import type React from "react";
import { useState } from "react";
import { saveBlob } from "../../lib/download";
import type { ReportPreset } from "../../lib/reportRanges";
import { Button } from "../common/Button";

/** The date range presets, in the order they are shown. */
const PRESETS: { value: ReportPreset; label: string }[] = [
  { value: "this_term", label: "This term" },
  { value: "last_30_days", label: "Last 30 days" },
  { value: "last_90_days", label: "Last 90 days" },
];

/** Props for {@link ReportRangePresets}. */
export interface ReportRangePresetsProps {
  value: ReportPreset;
  onChange: (preset: ReportPreset) => void;
  /** False when there is no current term, so "This term" cannot be shown. */
  thisTermAvailable: boolean;
}

/**
 * Three toggle buttons for the report date ranges. The pressed one is announced as pressed.
 *
 * @param props - The selected preset, its change handler, and whether "This term" applies.
 * @returns A labelled group of toggle buttons.
 */
export const ReportRangePresets: React.FC<ReportRangePresetsProps> = ({
  value,
  onChange,
  thisTermAvailable,
}) => (
  <fieldset className="flex min-w-0 flex-wrap gap-2 border-0 p-0">
    <legend className="sr-only">Date range</legend>
    {PRESETS.map((preset) => {
      const unavailable = preset.value === "this_term" && !thisTermAvailable;
      const pressed = preset.value === value;
      return (
        <button
          key={preset.value}
          type="button"
          aria-pressed={pressed}
          disabled={unavailable}
          onClick={() => onChange(preset.value)}
          className={`min-h-11 rounded-control border px-3 text-small font-semibold cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 ${
            pressed
              ? "border-primary bg-surface-tint text-text"
              : "border-control bg-surface text-text hover:bg-surface-subtle"
          }`}
        >
          {preset.label}
        </button>
      );
    })}
  </fieldset>
);

/**
 * Formats a count for a tile or a table cell. A suppressed count shows as "Hidden" and not as
 * "<5", because a larger count is withheld too when the total would give a small one away. A count
 * that has no rollup yet shows as "Not counted yet".
 *
 * @param value - The count, or null.
 * @param suppressed - True when the count was withheld under the small-number rule.
 * @returns The text to show.
 */
export function formatCount(value: number | null, suppressed = false): string {
  if (suppressed) return "Hidden";
  if (value === null) return "Not counted yet";
  return value.toLocaleString("en-GB");
}

/**
 * Formats a share as a whole percentage.
 *
 * @param rate - Share between 0 and 1, or null when there were no RSVPs to divide by.
 * @returns A whole percentage, or "No RSVPs" when the rate is unknown.
 */
export function formatRate(rate: number | null): string {
  if (rate === null) return "No RSVPs";
  return `${Math.round(rate * 100)}%`;
}

/**
 * Writes a campus day as a short label for chart axes, for example "5 Oct".
 *
 * @param day - Calendar day as YYYY-MM-DD.
 * @returns The short label.
 */
export function shortDay(day: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(new Date(`${day}T00:00:00Z`));
}

/** Props for {@link StatTile}. */
export interface StatTileProps {
  label: string;
  value: string;
  note?: string;
}

/**
 * One headline number. It is a description list item, so the label and value are read together.
 *
 * @param props - Label, formatted value and an optional short note.
 * @returns The tile.
 */
export const StatTile: React.FC<StatTileProps> = ({ label, value, note }) => (
  <div className="rounded-control border border-border bg-surface p-3">
    <dt className="text-small text-muted">{label}</dt>
    <dd className="m-0 text-title font-semibold tabular-nums text-text">{value}</dd>
    {note && <dd className="m-0 text-small text-muted">{note}</dd>}
  </div>
);

/** Props for {@link CsvDownloadButton}. */
export interface CsvDownloadButtonProps {
  label: string;
  /** Fetches the CSV blob and its suggested filename. */
  onDownload: () => Promise<{ blob: Blob; filename: string }>;
}

/**
 * Button that downloads one report table as CSV. In a row of buttons it is as tall as the others,
 * and a failure is shown under the row.
 *
 * @param props - Button label and the download function.
 * @returns The button and an error message when the download fails.
 */
export const CsvDownloadButton: React.FC<CsvDownloadButtonProps> = ({ label, onDownload }) => {
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const download = async () => {
    setIsLoading(true);
    setError(null);
    try {
      const { blob, filename } = await onDownload();
      saveBlob(blob, filename);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Download failed. Try again.");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <>
      <Button type="button" variant="outline" isLoading={isLoading} onClick={download}>
        {label}
      </Button>
      {error && (
        <p role="alert" className="order-last basis-full text-small text-danger-text">
          {error}
        </p>
      )}
    </>
  );
};

/**
 * Campus analytics for staff: a date range, headline numbers, a check-in line chart, events by
 * category, clubs by check-ins, and CSV downloads of each table. Compact density, because this
 * is an office screen. The server enforces the staff rule and the small-number rule.
 */

import type React from "react";
import { useState } from "react";
import { useBrand } from "../../hooks/useBrand";
import { useCampusReport } from "../../hooks/useReports";
import { useTerms } from "../../hooks/useTerms";
import { fetchReportCsv } from "../../lib/api";
import { campusToday, formatDay, presetRange, type ReportPreset } from "../../lib/reportRanges";
import type { CampusReport, ReportSeriesPoint } from "../../types";
import { Alert } from "../common/Alert";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { Skeleton } from "../common/Skeleton";
import { BarChart } from "../reports/BarChart";
import { LineChart } from "../reports/LineChart";
import {
  CsvDownloadButton,
  formatCount,
  formatRate,
  ReportRangePresets,
  StatTile,
  shortDay,
} from "../reports/ReportParts";

const CAMPUS_PATH = "/api/v1/reports/campus/";

/** Columns of the daily or weekly figures table. */
function seriesColumns(periodHeader: string): DataTableColumn<ReportSeriesPoint>[] {
  return [
    { key: "period", header: periodHeader, cell: (row) => shortDay(row.start), rowHeader: true },
    {
      key: "events",
      header: "Events",
      cell: (row) => formatCount(row.events_held),
      align: "right",
    },
    { key: "rsvps", header: "RSVPs", cell: (row) => formatCount(row.rsvps), align: "right" },
    {
      key: "attendances",
      header: "Check-ins",
      cell: (row) => formatCount(row.attendances),
      align: "right",
    },
    {
      key: "no_shows",
      header: "No-shows",
      cell: (row) => formatCount(row.no_shows),
      align: "right",
    },
    {
      key: "new_members",
      header: "New members",
      cell: (row) => formatCount(row.new_members),
      align: "right",
    },
  ];
}

/** Rows of the clubs-by-check-ins table. */
type ClubRow = CampusReport["clubs_by_activity"][number];
/** Rows of the events-by-category table. */
type CategoryRow = CampusReport["events_by_category"][number];

/**
 * Staff reports screen.
 *
 * @returns The campus analytics page.
 */
export const ReportsPage: React.FC = () => {
  const [openedAt] = useState(() => new Date());
  const today = campusToday(useBrand().campus_timezone, openedAt);
  const [preset, setPreset] = useState<ReportPreset>("last_30_days");
  const terms = useTerms();
  const currentTerm = terms.data?.find((term) => term.is_current) ?? null;
  const range = presetRange(preset, today, currentTerm);
  const report = useCampusReport(range);
  const data = report.data;

  return (
    <div data-density="compact" className="mx-auto w-full max-w-[960px] space-y-6 px-4 py-6">
      <header className="space-y-1">
        <h1 className="text-title text-text">Reports</h1>
        <p className="text-body text-muted">
          Campus activity for complete days. Totals and daily figures are exact, because staff can
          already see every roster.
        </p>
        <p className="text-body text-muted">
          The breakdowns by club and by category hide counts of 1 to 4. If the total would give a
          hidden count away, the next smallest count is hidden too.
        </p>
      </header>

      <ReportRangePresets
        value={preset}
        onChange={setPreset}
        thisTermAvailable={currentTerm !== null}
      />

      {range ? (
        <p className="text-small text-muted">
          {formatDay(range.from)} to {formatDay(range.to)}
          {data?.granularity === "week" && " · Weeks start on Monday"}
        </p>
      ) : (
        <p className="text-small text-muted">This term has no complete days to report yet.</p>
      )}

      {report.isLoading && range && <Skeleton className="h-64 w-full rounded-card" />}
      {report.isError && (
        <Alert variant="danger" title="Reports could not load">
          Reload the page to try again.
        </Alert>
      )}

      {data && range && (
        <>
          {data.days_missing > 0 && (
            <Alert variant="info" title="Some days are not counted yet">
              {data.days_missing} {data.days_missing === 1 ? "day" : "days"} in this range have no
              figures yet. They show as &ldquo;Not counted yet&rdquo;.
            </Alert>
          )}

          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <StatTile label="Events held" value={formatCount(data.totals.events_held)} />
            <StatTile label="RSVPs" value={formatCount(data.totals.rsvps)} />
            <StatTile label="Check-ins" value={formatCount(data.totals.attendances)} />
            <StatTile label="Unique students" value={formatCount(data.totals.unique_attendees)} />
            <StatTile label="No-show rate" value={formatRate(data.totals.no_show_rate)} />
            <StatTile
              label="First-time students"
              value={formatCount(data.totals.first_time_attendees)}
            />
            <StatTile label="New club members" value={formatCount(data.totals.new_members)} />
            <StatTile
              label="Club members now"
              value={formatCount(data.totals.active_members)}
              note={data.data_through ? `Counted to ${formatDay(data.data_through)}` : undefined}
            />
          </dl>

          <section aria-labelledby="checkins-heading" className="space-y-3">
            <h2 id="checkins-heading" className="text-heading text-text">
              Check-ins over time
            </h2>
            <LineChart
              label={`Check-ins per ${data.granularity === "week" ? "week" : "day"}, ${formatDay(range.from)} to ${formatDay(range.to)}`}
              points={data.series.map((point) => ({
                label: shortDay(point.start),
                value: point.attendances,
              }))}
              emptyText="No check-ins in this range yet."
            />
            <DataTable
              caption={`Figures by ${data.granularity === "week" ? "week" : "day"}`}
              columns={seriesColumns(data.granularity === "week" ? "Week starting" : "Day")}
              rows={data.series}
              rowKey={(row) => row.start}
            />
          </section>

          <section aria-labelledby="category-heading" className="space-y-3">
            <h2 id="category-heading" className="text-heading text-text">
              Events by category
            </h2>
            <BarChart
              label="Events by category"
              bars={data.events_by_category.map((row) => ({
                label: row.label,
                value: row.events,
                valueText: formatCount(row.events, row.suppressed),
              }))}
              emptyText="No events in this range yet."
            />
            <DataTable<CategoryRow>
              caption="Events by category"
              columns={[
                { key: "label", header: "Category", cell: (row) => row.label, rowHeader: true },
                {
                  key: "events",
                  header: "Events",
                  cell: (row) => formatCount(row.events, row.suppressed),
                  align: "right",
                },
              ]}
              rows={data.events_by_category}
              rowKey={(row) => row.category}
              empty="No events in this range."
            />
          </section>

          <section aria-labelledby="clubs-heading" className="space-y-3">
            <h2 id="clubs-heading" className="text-heading text-text">
              Clubs by check-ins
            </h2>
            <p className="text-small text-muted">
              Up to 20 clubs are listed here. The CSV file has every club with a check-in.
            </p>
            <DataTable<ClubRow>
              caption="Clubs by check-ins"
              columns={[
                { key: "name", header: "Club", cell: (row) => row.name, rowHeader: true },
                {
                  key: "attendances",
                  header: "Check-ins",
                  cell: (row) => formatCount(row.attendances, row.suppressed),
                  align: "right",
                },
              ]}
              rows={data.clubs_by_activity}
              rowKey={(row) => row.organization_id}
              empty="No club check-ins in this range."
            />
          </section>

          <section aria-labelledby="downloads-heading" className="space-y-3">
            <h2 id="downloads-heading" className="text-heading text-text">
              Download
            </h2>
            <div className="flex flex-wrap gap-3">
              <CsvDownloadButton
                label="Daily figures (CSV)"
                onDownload={() => fetchReportCsv(CAMPUS_PATH, range, "series")}
              />
              <CsvDownloadButton
                label="Clubs by check-ins (CSV)"
                onDownload={() => fetchReportCsv(CAMPUS_PATH, range, "clubs")}
              />
              <CsvDownloadButton
                label="Events by category (CSV)"
                onDownload={() => fetchReportCsv(CAMPUS_PATH, range, "categories")}
              />
            </div>
          </section>
        </>
      )}
    </div>
  );
};

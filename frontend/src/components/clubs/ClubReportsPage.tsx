/**
 * Reports for one club, for its officers and for campus staff: headline numbers, a members-over
 * time line chart, attendance for up to 20 events, and CSV downloads. Students and other
 * members never see it. The server enforces the same rule.
 */

import type React from "react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useAuth } from "../../hooks/useAuth";
import { useBrand } from "../../hooks/useBrand";
import { useOrganization } from "../../hooks/useOrganizations";
import { useOrganizationReport } from "../../hooks/useReports";
import { useTerms } from "../../hooks/useTerms";
import { fetchReportCsv } from "../../lib/api";
import { campusToday, formatDay, presetRange, type ReportPreset } from "../../lib/reportRanges";
import type { OrganizationReport, ReportSeriesPoint } from "../../types";
import { Alert } from "../common/Alert";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { ForbiddenPage } from "../common/ForbiddenPage";
import { Skeleton } from "../common/Skeleton";
import { LineChart } from "../reports/LineChart";
import {
  CsvDownloadButton,
  formatCount,
  formatRate,
  ReportRangePresets,
  StatTile,
  shortDay,
} from "../reports/ReportParts";

/** Columns of the members-over-time table. */
function memberColumns(periodHeader: string): DataTableColumn<ReportSeriesPoint>[] {
  return [
    { key: "period", header: periodHeader, cell: (row) => shortDay(row.start), rowHeader: true },
    {
      key: "members",
      header: "Members",
      cell: (row) => formatCount(row.active_members),
      align: "right",
    },
    {
      key: "new",
      header: "New members",
      cell: (row) => formatCount(row.new_members),
      align: "right",
    },
    {
      key: "attendances",
      header: "Check-ins",
      cell: (row) => formatCount(row.attendances),
      align: "right",
    },
  ];
}

/** The events table columns, one row per event of the report. */
type EventRow = OrganizationReport["events"][number];
const EVENT_COLUMNS: DataTableColumn<EventRow>[] = [
  { key: "title", header: "Event", cell: (row) => row.title, rowHeader: true },
  {
    key: "when",
    header: "When",
    cell: (row) =>
      new Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeStyle: "short" }).format(
        new Date(row.starts_at),
      ),
  },
  {
    key: "rsvps",
    header: "RSVPs",
    cell: (row) => formatCount(row.rsvps),
    align: "right",
  },
  {
    key: "attendances",
    header: "Check-ins",
    cell: (row) => formatCount(row.attendances),
    align: "right",
  },
];

/**
 * The club reports screen.
 *
 * @returns The report for the club named in the URL, or an explanation when it is not available.
 */
export const ClubReportsPage: React.FC = () => {
  const { slug = "" } = useParams();
  const { user } = useAuth();
  const organization = useOrganization(slug);
  const [openedAt] = useState(() => new Date());
  const today = campusToday(useBrand().campus_timezone, openedAt);
  const [preset, setPreset] = useState<ReportPreset>("last_30_days");
  const terms = useTerms();
  const currentTerm = terms.data?.find((term) => term.is_current) ?? null;
  const range = presetRange(preset, today, currentTerm);
  const org = organization.data;
  const canView = Boolean(user?.is_staff || org?.is_officer || org?.can_manage);
  const report = useOrganizationReport(canView ? org?.id : null, range);
  const data = report.data;

  if (organization.isLoading) {
    return <Skeleton className="mx-auto my-6 h-96 w-full max-w-[960px] rounded-card" />;
  }
  if (organization.isError || !org) {
    return (
      <ForbiddenPage
        title="Could not load this club"
        description="Reload the page to try again. If this keeps happening, contact campus support."
      />
    );
  }
  if (!canView) {
    return (
      <ForbiddenPage
        title="Officer access required"
        description="Only officers of this club and campus staff can see its reports."
      />
    );
  }

  const reportPath = `/api/v1/reports/organizations/${org.id}/`;

  return (
    <div data-density="compact" className="mx-auto w-full max-w-[960px] space-y-6 px-4 py-6">
      <nav aria-label="Breadcrumb">
        <Link to={`/clubs/${org.slug}`} className="text-small font-semibold text-link underline">
          Back to {org.name}
        </Link>
      </nav>
      <header className="space-y-1">
        <h1 className="text-title text-text">Reports for {org.name}</h1>
        <p className="text-body text-muted">
          Activity for complete days. Co-hosted events count for the club that runs them. Counts are
          exact, because you can already see your members.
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
              figures yet.
            </Alert>
          )}

          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <StatTile label="Events held" value={formatCount(data.totals.events_held)} />
            <StatTile label="Check-ins" value={formatCount(data.totals.attendances)} />
            <StatTile label="Unique students" value={formatCount(data.totals.unique_attendees)} />
            <StatTile
              label="Repeat attendees"
              value={formatCount(data.totals.repeat_attendees)}
              note="Students who came to two or more events"
            />
            <StatTile label="No-show rate" value={formatRate(data.totals.no_show_rate)} />
            <StatTile
              label="Members now"
              value={formatCount(data.series.at(-1)?.active_members ?? null)}
            />
          </dl>

          <section aria-labelledby="members-heading" className="space-y-3">
            <h2 id="members-heading" className="text-heading text-text">
              Members over time
            </h2>
            <LineChart
              label={`Club members per ${data.granularity === "week" ? "week" : "day"}`}
              points={data.series.map((point) => ({
                label: shortDay(point.start),
                value: point.active_members,
              }))}
              emptyText="No member figures in this range yet."
            />
            <DataTable
              caption={`Members by ${data.granularity === "week" ? "week" : "day"}`}
              columns={memberColumns(data.granularity === "week" ? "Week starting" : "Day")}
              rows={data.series}
              rowKey={(row) => row.start}
            />
          </section>

          <section aria-labelledby="events-heading" className="space-y-3">
            <h2 id="events-heading" className="text-heading text-text">
              Attendance per event
            </h2>
            <p className="text-small text-muted">
              Up to 20 events are listed here, newest first. The CSV file has every event in this
              range.
            </p>
            <DataTable
              caption="Attendance per event"
              columns={EVENT_COLUMNS}
              rows={data.events}
              rowKey={(row) => row.event_id}
              empty="No events in this range."
            />
          </section>

          <section aria-labelledby="club-downloads-heading" className="space-y-3">
            <h2 id="club-downloads-heading" className="text-heading text-text">
              Download
            </h2>
            <div className="flex flex-wrap gap-3">
              <CsvDownloadButton
                label="Daily figures (CSV)"
                onDownload={() => fetchReportCsv(reportPath, range, "series")}
              />
              <CsvDownloadButton
                label="Events (CSV)"
                onDownload={() => fetchReportCsv(reportPath, range, "events")}
              />
            </div>
          </section>
        </>
      )}
    </div>
  );
};

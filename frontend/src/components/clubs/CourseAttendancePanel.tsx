/**
 * Attendance summary for course space officers: how many registered learners attended each event
 * in the space. Shows counts only, never names.
 */

import { ShieldCheck } from "lucide-react";
import type React from "react";
import { useCourseAttendanceSummary } from "../../hooks/useCourses";
import { formatEventSchedule } from "../../lib/eventTime";
import type { CourseAttendanceSummary, CourseSummary } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { DataTable, type DataTableColumn } from "../common/DataTable";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";

const COLUMNS: DataTableColumn<CourseAttendanceSummary>[] = [
  {
    key: "event",
    header: "Event",
    rowHeader: true,
    sortValue: (row) => row.starts_at,
    cell: (row) => (
      <>
        <span className="block">{row.title}</span>
        <span className="block text-small font-normal text-muted">
          {formatEventSchedule(row.starts_at, row.ends_at)}
        </span>
      </>
    ),
  },
  {
    key: "registered",
    header: "Registered",
    align: "right",
    sortValue: (row) => row.registered_count,
    cell: (row) => row.registered_count,
  },
  {
    key: "attended",
    header: "Attended",
    align: "right",
    sortValue: (row) => row.attended_count,
    cell: (row) => row.attended_count,
  },
];

export interface CourseAttendancePanelProps {
  /** The synced course behind the space whose events are summarised. */
  course: CourseSummary;
}

/**
 * Table of registered and attended counts per event, for officers of a course space.
 *
 * @param props - The course whose attendance summary to show.
 * @returns Attendance section for the course space profile.
 */
export const CourseAttendancePanel: React.FC<CourseAttendancePanelProps> = ({ course }) => {
  const { data, isLoading, isError, refetch } = useCourseAttendanceSummary(course.id);

  return (
    <section aria-labelledby="course-attendance-heading">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <h2
          id="course-attendance-heading"
          className="text-heading text-text flex items-center gap-2"
        >
          <ShieldCheck className="size-5 text-muted" aria-hidden="true" />
          <span>Attendance</span>
        </h2>
      </div>

      {isError ? (
        <Alert
          variant="danger"
          action={
            <Button variant="outline" size="sm" onClick={() => refetch()}>
              Retry
            </Button>
          }
        >
          Attendance could not be loaded.
        </Alert>
      ) : isLoading ? (
        <Skeleton className="h-32 w-full rounded-card" />
      ) : !data || data.length === 0 ? (
        <EmptyState
          icon={<ShieldCheck className="w-6 h-6 text-muted" aria-hidden="true" />}
          title="No events to summarise"
          description="Attendance appears here once this space has scheduled events."
        />
      ) : (
        <DataTable
          caption="Registered and attended counts for each event in this course space"
          hideCaption
          columns={COLUMNS}
          rows={data}
          rowKey={(row) => row.event_id}
        />
      )}
    </section>
  );
};

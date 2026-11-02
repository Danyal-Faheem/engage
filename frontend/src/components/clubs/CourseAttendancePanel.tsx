/**
 * Attendance summary for course space officers: how many registered learners attended each event
 * in the space. Shows counts only, never names.
 */

import { ShieldCheck } from "lucide-react";
import type React from "react";
import { useCourseAttendanceSummary } from "../../hooks/useCourses";
import { formatEventSchedule } from "../../lib/eventTime";
import type { CourseSummary } from "../../types";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";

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
    <section
      aria-labelledby="course-attendance-heading"
      className="mt-8 pt-6 border-t border-stone-100 dark:border-stone-800"
    >
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <h2
          id="course-attendance-heading"
          className="text-xs font-bold uppercase tracking-wider text-stone-500 dark:text-stone-400 flex items-center gap-1.5"
        >
          <ShieldCheck className="w-3.5 h-3.5" />
          <span>Attendance</span>
        </h2>
      </div>

      {isError ? (
        <div
          role="alert"
          className="rounded-2xl p-4 bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900/60 text-xs text-rose-700 dark:text-rose-300 flex items-center justify-between gap-3"
        >
          <span>Attendance could not be loaded.</span>
          <button
            type="button"
            onClick={() => refetch()}
            className="text-xs font-semibold underline underline-offset-2"
          >
            Retry
          </button>
        </div>
      ) : isLoading ? (
        <Skeleton className="h-32 w-full rounded-2xl" />
      ) : !data || data.length === 0 ? (
        <EmptyState
          icon={<ShieldCheck className="w-6 h-6 text-stone-500 dark:text-stone-400" />}
          title="No events to summarise"
          description="Attendance appears here once this space has scheduled events."
        />
      ) : (
        <div className="overflow-x-auto rounded-2xl border border-stone-200/80 dark:border-stone-800 bg-white dark:bg-stone-900">
          <table className="w-full min-w-[30rem] text-left text-sm">
            <caption className="sr-only">
              Registered and attended counts for each event in this course space
            </caption>
            <thead className="bg-stone-50 dark:bg-stone-800/60 text-xs text-stone-600 dark:text-stone-300">
              <tr>
                <th scope="col" className="px-4 py-2.5 font-semibold">
                  Event
                </th>
                <th scope="col" className="px-4 py-2.5 font-semibold text-right">
                  Registered
                </th>
                <th scope="col" className="px-4 py-2.5 font-semibold text-right">
                  Attended
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-100 dark:divide-stone-800">
              {data.map((row) => (
                <tr key={row.event_id}>
                  <th
                    scope="row"
                    className="px-4 py-3 font-medium text-stone-900 dark:text-stone-100"
                  >
                    <span className="block">{row.title}</span>
                    <span className="block text-xs font-normal text-stone-600 dark:text-stone-300">
                      {formatEventSchedule(row.starts_at, row.ends_at)}
                    </span>
                  </th>
                  <td className="px-4 py-3 text-right tabular-nums text-stone-900 dark:text-stone-100">
                    {row.registered_count}
                  </td>
                  <td className="px-4 py-3 text-right tabular-nums text-stone-900 dark:text-stone-100">
                    {row.attended_count}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};

/**
 * "Your courses" on My Involvement: the course spaces the learner belongs to, the switch that
 * controls whether their memberships count in other people's course recommendations, and the
 * disclosure of what Engage mirrors from the LMS.
 */

import { BookOpen, ChevronDown, ShieldCheck } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useCourseData } from "../../hooks/useCourses";
import { useUpdateUserPreferences, useUserPreferences } from "../../hooks/useUserPreferences";
import { ApiError } from "../../lib/api";
import { fluidSpring } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { Membership } from "../../types";
import { Badge } from "../common/Badge";
import { EmptyState } from "../common/EmptyState";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";

/**
 * Formats an ISO timestamp for the disclosure, or says it has never synced.
 *
 * @param value - ISO 8601 timestamp, or null.
 * @returns A locale date, or "never synced".
 */
function syncedLabel(value: string | null): string {
  return value ? new Date(value).toLocaleDateString() : "never synced";
}

/**
 * The course-signal switch. Turning it off removes the learner from other people's peer counts.
 *
 * @returns Labelled switch with its explanation and any save error.
 */
const CourseSignalsSwitch: React.FC = () => {
  const preferences = useUserPreferences();
  const update = useUpdateUserPreferences();

  if (preferences.isError) {
    return (
      <p role="alert" className="text-xs text-rose-700 dark:text-rose-300">
        Your privacy settings could not be loaded. Refresh the page to try again.
      </p>
    );
  }
  if (preferences.isLoading || !preferences.data) {
    return <Skeleton className="h-8 w-14 rounded-full" />;
  }

  const enabled = preferences.data.share_course_signals;

  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0 space-y-1">
        <p
          id="course-signals-label"
          className="text-sm font-semibold text-stone-900 dark:text-stone-100"
        >
          Count me in course recommendations
        </p>
        <p className="text-xs text-stone-600 dark:text-stone-300 leading-relaxed">
          Clubs that people in your courses join are suggested with a count, such as “5+ people in
          your courses”. Turning this off removes you from those counts straight away.
        </p>
        {update.isError && (
          <p role="alert" className="text-xs text-rose-700 dark:text-rose-300">
            {update.error.message}
          </p>
        )}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        aria-labelledby="course-signals-label"
        disabled={update.isPending}
        onClick={() => update.mutate({ share_course_signals: !enabled })}
        className={cn(
          "relative inline-flex h-7 w-12 flex-shrink-0 items-center rounded-full p-0.5 transition-colors cursor-pointer disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400 focus-visible:ring-offset-2 dark:focus-visible:ring-offset-stone-900",
          enabled ? "bg-stone-900 dark:bg-stone-100" : "bg-stone-300 dark:bg-stone-700",
        )}
      >
        <motion.span
          aria-hidden="true"
          className="block h-6 w-6 rounded-full bg-white dark:bg-stone-900 shadow-sm"
          animate={{ x: enabled ? 20 : 0 }}
          transition={fluidSpring}
        />
      </button>
    </div>
  );
};

/**
 * Discloses which course data Engage mirrors for the learner. Hidden when the endpoint is not
 * deployed (404), so the page does not show an error for a feature that is off.
 *
 * @returns Native disclosure with the mirrored courses and groups, or nothing.
 */
const CourseDataDisclosure: React.FC = () => {
  const courseData = useCourseData();

  if (courseData.error instanceof ApiError && courseData.error.status === 404) {
    return null;
  }
  if (courseData.isError) {
    return (
      <p role="alert" className="text-xs text-rose-700 dark:text-rose-300">
        Course data could not be loaded.
      </p>
    );
  }
  if (courseData.isLoading || !courseData.data) {
    return <Skeleton className="h-10 w-full rounded-xl" />;
  }

  const courses = courseData.data;
  // ISO timestamps in UTC compare correctly as strings, so the newest sync is the largest one.
  const lastSyncedAt = courses.reduce<string | null>(
    (latest, course) =>
      course.synced_at && (!latest || course.synced_at > latest) ? course.synced_at : latest,
    null,
  );

  return (
    <details className="group rounded-xl border border-stone-200/80 dark:border-stone-800 bg-stone-50/60 dark:bg-stone-800/30 open:bg-white dark:open:bg-stone-900">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 p-3.5 text-sm font-semibold text-stone-900 dark:text-stone-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400 rounded-xl">
        <span className="flex items-center gap-2">
          <ShieldCheck className="w-4 h-4 text-stone-600 dark:text-stone-300" />
          <span>Course data Engage holds</span>
        </span>
        <ChevronDown className="w-4 h-4 text-stone-600 dark:text-stone-300 transition-transform group-open:rotate-180" />
      </summary>
      <div className="space-y-3 px-3.5 pb-3.5 text-xs text-stone-600 dark:text-stone-300 leading-relaxed">
        <p>
          For the courses you are enrolled in, Engage keeps your LMS username, enrolment role and
          group memberships. It does not keep your email address, name, grades or progress. Last
          synced {syncedLabel(lastSyncedAt)}.
        </p>
        {courses.length > 0 ? (
          <ul className="space-y-3">
            {courses.map((course) => (
              <li key={course.course_id}>
                <span className="font-semibold text-stone-900 dark:text-stone-100">
                  {course.title}
                </span>
                <span>
                  {" "}
                  · {course.role} · {course.is_active ? "enrolled" : "no longer enrolled"} · synced{" "}
                  {syncedLabel(course.synced_at)}
                </span>
                {course.groups.length > 0 && (
                  <ul className="mt-1 space-y-0.5 pl-3 border-l border-stone-200 dark:border-stone-700">
                    {course.groups.map((group, index) => (
                      <li key={`${group.kind}-${group.name}-${index}`}>
                        {group.name} ({group.kind})
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <p>No courses are mirrored for you yet.</p>
        )}
      </div>
    </details>
  );
};

export interface YourCoursesSectionProps {
  /** Memberships whose organization is a course space. */
  spaces: Membership[];
  /** Whether the involvement payload is still loading. */
  isLoading: boolean;
}

/**
 * The course spaces section of My Involvement, with the privacy switch and course data disclosure.
 *
 * @param props - Course space memberships and their loading state.
 * @returns Section element for the involvement page.
 */
export const YourCoursesSection: React.FC<YourCoursesSectionProps> = ({ spaces, isLoading }) => {
  const contextId = useCourseContext() ?? undefined;
  const base = contextId ? `/c/${contextId}` : "";

  return (
    <section aria-labelledby="your-courses-heading" className="space-y-4">
      <div className="flex items-center justify-between">
        <h2
          id="your-courses-heading"
          className="text-lg font-bold text-stone-900 dark:text-stone-100 tracking-tight flex items-center gap-2"
        >
          <BookOpen className="w-4 h-4 text-stone-500 dark:text-stone-400" />
          <span>Your courses</span>
        </h2>
        <span className="text-xs text-stone-500 dark:text-stone-400 font-medium">
          {spaces.length} {spaces.length === 1 ? "space" : "spaces"}
        </span>
      </div>

      {isLoading ? (
        <Skeleton className="h-20 w-full rounded-2xl" />
      ) : spaces.length > 0 ? (
        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          {spaces.map((membership) => (
            <li key={membership.id}>
              <Link
                to={`${base}/clubs/${membership.organization.slug}`}
                className="rounded-2xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-4 flex items-center justify-between gap-4 hover:bg-stone-50 dark:hover:bg-stone-800/50 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-stone-400"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <div className="w-12 h-12 rounded-xl overflow-hidden bg-stone-100 dark:bg-stone-800 border border-stone-200/60 dark:border-stone-700/60 flex-shrink-0">
                    <OrganizationLogo
                      name={membership.organization.name}
                      logoUrl={membership.organization.logo_url}
                      decorative
                      className="w-full h-full"
                      textClassName="text-xs"
                    />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-sm font-bold text-stone-900 dark:text-stone-100 truncate">
                      {membership.organization.name}
                    </h3>
                    <p className="text-xs text-stone-500 dark:text-stone-400 mt-0.5">
                      Member since {new Date(membership.created_at).toLocaleDateString()}
                    </p>
                  </div>
                </div>
                <Badge variant="course_space" size="sm" className="flex-shrink-0">
                  Course space
                </Badge>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState
          icon={<BookOpen className="w-6 h-6 text-stone-500 dark:text-stone-400" />}
          title="No course spaces yet"
          description="When your LMS enrolment is synced, the spaces for your courses and groups appear here."
        />
      )}

      <div className="rounded-3xl bg-white dark:bg-stone-900 border border-stone-200/90 dark:border-stone-800 p-6 sm:p-7 space-y-5">
        <div>
          <h3 className="text-base font-bold text-stone-900 dark:text-stone-100 tracking-tight">
            Course privacy
          </h3>
          <p className="text-xs text-stone-500 dark:text-stone-400 mt-0.5">
            Control how your course enrolments are used, and see what Engage holds.
          </p>
        </div>
        <CourseSignalsSwitch />
        <CourseDataDisclosure />
      </div>
    </section>
  );
};

/**
 * Course spaces and Privacy on My activity: the course spaces the learner belongs to, the switch
 * that controls whether their memberships count in other people's course recommendations, and
 * the disclosure of what Engage mirrors from the LMS.
 */

import { ChevronDown } from "lucide-react";
import { motion } from "motion/react";
import type React from "react";
import { useCourseContext } from "../../context/CourseContext";
import { useCourseData } from "../../hooks/useCourses";
import { useUpdateUserPreferences, useUserPreferences } from "../../hooks/useUserPreferences";
import { ApiError } from "../../lib/api";
import { fluidSpring } from "../../lib/motion";
import { cn } from "../../lib/utils";
import type { Membership } from "../../types";
import { EmptyState } from "../common/EmptyState";
import { ListRow } from "../common/ListRow";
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
      <p role="alert" className="text-small text-danger-text">
        Your privacy settings could not be loaded. Refresh the page to try again.
      </p>
    );
  }
  if (preferences.isLoading || !preferences.data) {
    return <Skeleton className="h-11 w-14 rounded-full" />;
  }

  const enabled = preferences.data.share_course_signals;

  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0 space-y-1">
        <p id="course-signals-label" className="text-subheading text-text">
          Include me in course recommendations
        </p>
        <p className="text-small text-muted">
          Clubs that people in your courses join are suggested with a count, such as “5+ people in
          your courses”. Turning this off removes you from those counts straight away.
        </p>
        {update.isError && (
          <p role="alert" className="text-small text-danger-text">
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
        className="flex h-11 w-14 shrink-0 cursor-pointer items-center justify-center rounded-control disabled:opacity-60"
      >
        <span
          className={cn(
            "relative inline-flex h-7 w-12 items-center rounded-full p-0.5 transition-colors",
            enabled ? "bg-primary" : "bg-control",
          )}
        >
          <motion.span
            aria-hidden="true"
            className="block h-6 w-6 rounded-full bg-surface-raised shadow-sm"
            animate={{ x: enabled ? 20 : 0 }}
            transition={fluidSpring}
          />
        </span>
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
      <p role="alert" className="text-small text-danger-text">
        Course data could not be loaded.
      </p>
    );
  }
  if (courseData.isLoading || !courseData.data) {
    return <Skeleton className="h-11 w-full rounded-card" />;
  }

  const courses = courseData.data;
  // ISO timestamps in UTC compare correctly as strings, so the newest sync is the largest one.
  const lastSyncedAt = courses.reduce<string | null>(
    (latest, course) =>
      course.synced_at && (!latest || course.synced_at > latest) ? course.synced_at : latest,
    null,
  );

  return (
    <details className="group rounded-card border border-border">
      <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 rounded-card px-3.5 py-2 text-subheading text-text">
        <span>What Engage stores</span>
        <ChevronDown
          className="size-4 text-muted transition-transform group-open:rotate-180"
          aria-hidden="true"
        />
      </summary>
      <div className="space-y-3 px-3.5 pb-3.5 text-small text-muted">
        <p>
          For the courses you are enrolled in, Engage keeps your LMS username, enrolment role and
          group memberships. It does not keep your email address, name, grades or progress. Last
          synced {syncedLabel(lastSyncedAt)}.
        </p>
        {courses.length > 0 ? (
          <ul className="space-y-3">
            {courses.map((course) => (
              <li key={course.course_id}>
                <span className="font-semibold text-text">{course.title}</span>
                <span>
                  {" "}
                  · {course.role} · {course.is_active ? "enrolled" : "no longer enrolled"} · synced{" "}
                  {syncedLabel(course.synced_at)}
                </span>
                {course.groups.length > 0 && (
                  <ul className="mt-1 space-y-0.5 border-l border-border pl-3">
                    {course.groups.map((group) => (
                      <li key={`${group.kind}-${group.name}`}>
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
 * The Course spaces and Privacy sections of My activity.
 *
 * @param props - Course space memberships and their loading state.
 * @returns Two sections for the my-activity page.
 */
export const YourCoursesSection: React.FC<YourCoursesSectionProps> = ({ spaces, isLoading }) => {
  const contextId = useCourseContext() ?? undefined;
  const base = contextId ? `/c/${contextId}` : "";

  return (
    <>
      <section aria-labelledby="course-spaces-heading" className="space-y-2">
        <h2 id="course-spaces-heading" className="text-heading text-text">
          Course spaces
        </h2>
        {isLoading ? (
          <Skeleton className="h-14 w-full rounded-card" />
        ) : spaces.length > 0 ? (
          <ul>
            {spaces.map((membership) => (
              <ListRow
                key={membership.id}
                title={membership.organization.name}
                to={`${base}/clubs/${membership.organization.slug}`}
                meta={["Course space"]}
                leading={
                  <div className="size-10 overflow-hidden rounded-control border border-border">
                    <OrganizationLogo
                      name={membership.organization.name}
                      logoUrl={membership.organization.logo_url}
                      decorative
                      className="h-full w-full"
                      textClassName="text-xs"
                    />
                  </div>
                }
              />
            ))}
          </ul>
        ) : (
          <EmptyState
            title="You are not in any course spaces yet."
            description="They appear after your LMS enrolment syncs."
          />
        )}
      </section>

      <section aria-labelledby="privacy-heading" className="space-y-4">
        <h2 id="privacy-heading" className="text-heading text-text">
          Privacy
        </h2>
        <CourseSignalsSwitch />
        <CourseDataDisclosure />
      </section>
    </>
  );
};

/**
 * Sections only course spaces show on their club profile: where members come from, the one
 * deliberate exit with its explanation, and the space's upcoming events.
 */

import { LogOut, Plus } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useEvents } from "../../hooks/useEvents";
import { useLeaveOrganization } from "../../hooks/useOrganizations";
import { formatEventSchedule } from "../../lib/eventTime";
import type { Organization } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { ListRow } from "../common/ListRow";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";

/** Props for {@link CourseSpaceMembership}. */
export interface CourseSpaceMembershipProps {
  /** The course space being viewed. */
  organization: Organization;
}

/**
 * Explains how a course space gets its members. Joining is never offered, because enrolment
 * decides membership. A member gets a single Leave control, and a learner who left sees that
 * sync will not add them back while they stay enrolled.
 *
 * @param props - The course space.
 * @returns Membership status panel for the course space profile.
 */
export const CourseSpaceMembership: React.FC<CourseSpaceMembershipProps> = ({ organization }) => {
  const leaveMutation = useLeaveOrganization();
  const isCohort = Boolean(organization.site_group);
  const courseTitle = organization.site_group
    ? `your Moodle cohort ${organization.site_group.name}`
    : (organization.course?.title ?? "its course");
  const isMember = Boolean(organization.is_member);
  const hasLeft = organization.membership_status === "left";

  let explanation: string;
  if (isMember) {
    explanation = `Members come from ${courseTitle}. Leaving removes you from this space, and Engage will not add you back while you stay ${isCohort ? "in the cohort" : "enrolled"}.`;
  } else if (hasLeft) {
    explanation = `You left this space. Engage will not add you back while you stay ${isCohort ? "in" : "enrolled in"} ${courseTitle}.`;
  } else {
    const joinCopy = isCohort
      ? "Students in the cohort join automatically the first time they sign in to Engage."
      : "Students enrolled in the course join automatically the first time they sign in to Engage.";
    explanation = `Members come from ${courseTitle}. ${joinCopy}`;
  }

  return (
    <section
      aria-labelledby="course-space-membership"
      className="mt-5 flex flex-col justify-between gap-3 rounded-card border border-border bg-surface-subtle p-4 sm:flex-row sm:items-center"
    >
      <div className="min-w-0 space-y-1">
        <h2 id="course-space-membership" className="text-subheading text-text">
          {isMember ? "You are in this space" : "How people join this space"}
        </h2>
        <p className="text-small text-muted">{explanation}</p>
        {leaveMutation.isError && (
          <p role="alert" className="text-small text-danger-text">
            {leaveMutation.error.message}
          </p>
        )}
      </div>
      {isMember && (
        <Button
          variant="outline"
          isLoading={leaveMutation.isPending}
          onClick={() => leaveMutation.mutate(organization.id)}
          className="shrink-0 gap-1.5 self-start sm:self-auto"
        >
          <LogOut className="size-4" aria-hidden="true" />
          <span>Leave space</span>
        </Button>
      )}
    </section>
  );
};

/** Props for {@link CourseSpaceEvents}. */
export interface CourseSpaceEventsProps {
  /** The course space whose events are listed. */
  organization: Organization;
  /** Whether the viewer can schedule events here (course-space officer or staff). */
  canCreate: boolean;
}

/**
 * Upcoming events in a course space, soonest first. Officers also get a shortcut to schedule an
 * event already hosted by this space.
 *
 * @param props - The course space and whether the viewer can create events in it.
 * @returns Upcoming events list for the course space profile.
 */
export const CourseSpaceEvents: React.FC<CourseSpaceEventsProps> = ({
  organization,
  canCreate,
}) => {
  const contextId = useCourseContext() ?? undefined;
  const { data, isLoading, isError, refetch } = useEvents({
    tab: "upcoming",
    organization: organization.id,
  });
  // The API filters by organization; the client check keeps other spaces' events off this page.
  const events = (data?.pages.flatMap((page) => page.results) ?? []).filter(
    (event) => event.organization.id === organization.id,
  );
  const eventBase = contextId ? `/c/${contextId}/events` : "/events";

  return (
    <section aria-labelledby="course-space-events">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
        <h2 id="course-space-events" className="text-heading text-text">
          Upcoming events
        </h2>
        {canCreate && (
          <Link
            to={`/manage/events/new?organization=${organization.id}&audience=member`}
            className="inline-flex min-h-(--control-height) pointer-coarse:min-h-(--control-height-touch) items-center gap-1.5 rounded-control border border-control px-3 text-small font-semibold text-text transition-colors hover:bg-surface-subtle"
          >
            <Plus className="size-4" aria-hidden="true" />
            <span>Create event</span>
          </Link>
        )}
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
          Events could not be loaded. Check your connection and try again.
        </Alert>
      ) : isLoading ? (
        <div role="status" aria-busy="true" className="space-y-2">
          <span className="sr-only">Loading events</span>
          <Skeleton className="h-14 w-full" />
          <Skeleton className="h-14 w-full" />
        </div>
      ) : events.length > 0 ? (
        <ul className="border-t border-border">
          {events.map((event) => (
            <ListRow
              key={event.id}
              to={`${eventBase}/${event.id}`}
              title={event.title}
              meta={[
                formatEventSchedule(event.starts_at, event.ends_at, event.timezone),
                ...(event.location ? [event.location] : []),
              ]}
              status={event.status === "draft" ? <StatusBadge status="draft" /> : undefined}
            />
          ))}
        </ul>
      ) : (
        <EmptyState
          title="No upcoming events"
          description="Events published for this club or space appear here."
        />
      )}
    </section>
  );
};

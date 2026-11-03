/**
 * Sections only course spaces show on their club profile: where members come from, the one
 * deliberate exit with its explanation, and the space's upcoming events.
 */

import { CalendarDays, LogOut, MapPin, Plus } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useEvents } from "../../hooks/useEvents";
import { useLeaveOrganization } from "../../hooks/useOrganizations";
import { formatEventSchedule } from "../../lib/eventTime";
import type { Organization } from "../../types";
import { Badge } from "../common/Badge";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { Skeleton } from "../common/Skeleton";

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
  const courseTitle = organization.course?.title ?? "its course";
  const isMember = Boolean(organization.is_member);
  const hasLeft = organization.membership_status === "left";

  let explanation: string;
  if (isMember) {
    explanation = `Members come from ${courseTitle}. Leaving removes you from this space, and Engage will not add you back while you stay enrolled.`;
  } else if (hasLeft) {
    explanation = `You left this space. Engage will not add you back while you stay enrolled in ${courseTitle}.`;
  } else {
    explanation = `Members come from ${courseTitle}. Enrolling in the course adds you here automatically.`;
  }

  return (
    <section
      aria-labelledby="course-space-membership"
      className="mt-5 rounded-2xl border border-border bg-surface-subtle p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
    >
      <div className="min-w-0 space-y-1">
        <h2 id="course-space-membership" className="text-sm font-semibold text-text">
          {isMember ? "You are in this space" : "How people join this space"}
        </h2>
        <p className="text-xs text-muted leading-relaxed">{explanation}</p>
        {leaveMutation.isError && (
          <p role="alert" className="text-xs text-danger-text">
            {leaveMutation.error.message}
          </p>
        )}
      </div>
      {isMember && (
        <Button
          variant="outline"
          size="sm"
          isLoading={leaveMutation.isPending}
          onClick={() => leaveMutation.mutate(organization.id)}
          className="text-xs gap-1.5 self-start sm:self-auto flex-shrink-0"
        >
          <LogOut className="w-3.5 h-3.5" />
          <span>Leave space</span>
        </Button>
      )}
    </section>
  );
};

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
    <section aria-labelledby="course-space-events" className="mt-8 pt-6 border-t border-border">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <h2
          id="course-space-events"
          className="text-xs font-bold uppercase tracking-wider text-muted"
        >
          Upcoming events
        </h2>
        {canCreate && (
          <Link
            to={`/manage/events/new?organization=${organization.id}&audience=member`}
            className="inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1.5 rounded-lg border border-border text-text hover:bg-surface-subtle transition-colors"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Create event</span>
          </Link>
        )}
      </div>

      {isError ? (
        <div
          role="alert"
          className="rounded-2xl p-4 bg-danger-bg border border-danger/30 text-xs text-danger-text flex items-center justify-between gap-3"
        >
          <span>Could not load this space&apos;s events.</span>
          <Button variant="outline" size="sm" onClick={() => refetch()} className="text-xs">
            Retry
          </Button>
        </div>
      ) : isLoading ? (
        <div className="space-y-2">
          <Skeleton className="w-full h-16 rounded-xl" />
          <Skeleton className="w-full h-16 rounded-xl" />
        </div>
      ) : events.length > 0 ? (
        <ul className="divide-y divide-border rounded-2xl border border-border bg-surface-raised overflow-hidden">
          {events.map((event) => (
            <li key={event.id}>
              <Link
                to={`${eventBase}/${event.id}`}
                className="flex items-start justify-between gap-4 p-4 hover:bg-surface-subtle transition-colors"
              >
                <div className="min-w-0 space-y-1">
                  <p className="text-sm font-semibold text-text truncate">{event.title}</p>
                  <p className="flex items-center gap-1.5 text-xs text-muted">
                    <CalendarDays className="w-3.5 h-3.5 flex-shrink-0" />
                    <span>
                      {formatEventSchedule(event.starts_at, event.ends_at, event.timezone)}
                    </span>
                  </p>
                  {event.location && (
                    <p className="flex items-center gap-1.5 text-xs text-muted">
                      <MapPin className="w-3.5 h-3.5 flex-shrink-0" />
                      <span className="truncate">{event.location}</span>
                    </p>
                  )}
                </div>
                {event.status === "draft" && (
                  <Badge variant="default" size="sm" className="flex-shrink-0">
                    Draft
                  </Badge>
                )}
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState
          icon={<CalendarDays className="w-6 h-6 text-muted" />}
          title="No upcoming events"
          description="Events this course space schedules will appear here."
        />
      )}
    </section>
  );
};

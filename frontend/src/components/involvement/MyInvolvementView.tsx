import type React from "react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useEventFeedback } from "../../hooks/useEventFeedback";
import { useEvents } from "../../hooks/useEvents";
import { useInvolvement } from "../../hooks/useInvolvement";
import { useNow } from "../../hooks/useNow";
import { pickNextUp } from "../../lib/eventList";
import { formatRecordDay } from "../../lib/record";
import { pluralize } from "../../lib/utils";
import type { Attendance, CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { ListRow } from "../common/ListRow";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { attendanceStatusKind, StatusBadge } from "../common/StatusBadge";
import { CheckInModal } from "../events/CheckInModal";
import { NextUpStrip } from "../events/NextUpStrip";
import { CalendarFeedSection } from "./CalendarFeedSection";
import { YourCoursesSection } from "./YourCoursesSection";

const SUBTITLE = "Clubs you belong to and events you attended.";

/**
 * Formats a check-in instant as a short local date.
 *
 * @param value - ISO 8601 timestamp.
 * @returns Locale date, such as "3 Nov 2026".
 */
function shortDate(value: string): string {
  return new Date(value).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/** Props for {@link RemovedCheckInRow}. */
interface RemovedCheckInRowProps {
  /** A check-in that an officer has voided. */
  attendance: Attendance;
  /** Course prefix of the links, or an empty string. */
  base: string;
}

/**
 * A voided check-in, listed only while the student can still rate the event. One voided after the
 * event ended still counts for feedback, and the event may no longer be listed anywhere else.
 *
 * @param props - The check-in and the link prefix.
 * @returns The row, or null when there is nothing to rate.
 */
function RemovedCheckInRow({ attendance, base }: RemovedCheckInRowProps): React.JSX.Element | null {
  const event = attendance.registration.event;
  const { data } = useEventFeedback(event.id);
  if (!data?.can_give) return null;
  return (
    <ListRow
      title={event.title}
      to={`${base}/events/${event.id}`}
      meta={[shortDate(attendance.checked_in_at), event.organization?.name ?? event.location]}
      footer={
        <p className="text-small text-muted">Check-in removed. You can still rate this event.</p>
      }
    />
  );
}

/**
 * "My activity": a one-line summary, the next RSVP, clubs, attendance, course spaces, the
 * calendar feed and course-recommendation privacy. No pass card or tiles; plain lists.
 *
 * @returns The my-activity page body.
 */
export const MyInvolvementView: React.FC = () => {
  const { data: involvement, isLoading, isError, error, refetch } = useInvolvement();
  const contextId = useCourseContext() ?? undefined;
  const base = contextId ? `/c/${contextId}` : "";
  const now = useNow();

  const [checkInEvent, setCheckInEvent] = useState<CampusEvent | null>(null);
  const upcoming = useEvents({ tab: "upcoming", context: contextId });
  const nextUp = pickNextUp(upcoming.data?.pages.flatMap((page) => page.results) ?? [], now);

  const heading = (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 className="text-title text-text">My activity</h1>
        <p className="mt-1 text-body text-muted">{SUBTITLE}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Link
          to={`${base}/me/record`}
          className="inline-flex min-h-(--control-height-touch) items-center justify-center rounded-control border border-control bg-surface px-4 text-small font-semibold text-text transition-colors hover:bg-surface-subtle"
        >
          Your involvement record
        </Link>
        <Link
          to={`${base}/me/settings`}
          className="inline-flex min-h-(--control-height-touch) items-center justify-center rounded-control border border-control bg-surface px-4 text-small font-semibold text-text transition-colors hover:bg-surface-subtle"
        >
          Privacy &amp; account
        </Link>
      </div>
    </div>
  );

  if (isError) {
    return (
      <div className="space-y-6">
        {heading}
        <Alert
          variant="danger"
          aria-live="assertive"
          title="Failed to load your involvement records"
          action={
            <Button variant="outline" size="sm" onClick={() => refetch()}>
              Retry
            </Button>
          }
        >
          {error
            ? (error as Error).message
            : "An unexpected error occurred while retrieving your portfolio."}
        </Alert>
      </div>
    );
  }

  // Course spaces are memberships too, but they belong under "Course spaces", not the club list.
  const allMemberships = involvement?.memberships ?? [];
  const memberships = allMemberships.filter(
    (membership) => membership.organization.kind !== "course_space",
  );
  const courseSpaces = allMemberships.filter(
    (membership) => membership.organization.kind === "course_space",
  );
  const rsvps = (involvement?.registrations ?? []).filter(
    (registration) => registration.status === "registered",
  );
  const attendances = (involvement?.attendances ?? []).filter(
    (attendance) => !attendance.is_voided,
  );
  const removedCheckIns = (involvement?.attendances ?? []).filter(
    (attendance) => attendance.is_voided,
  );

  const clubCount = memberships.length;
  const summary = `${clubCount} ${pluralize(clubCount, "club")} · ${rsvps.length} ${pluralize(
    rsvps.length,
    "RSVP",
  )} · ${attendances.length} attended`;

  const linkButton =
    "inline-flex min-h-(--control-height-touch) items-center justify-center gap-1.5 rounded-control border border-primary bg-surface px-4 font-semibold text-link hover:bg-surface-tint";

  return (
    <div className="space-y-8">
      {heading}

      <p className="text-body text-text">{isLoading ? " " : summary}</p>

      {nextUp && (
        <NextUpStrip
          event={nextUp}
          to={`${base}/events/${nextUp.id}`}
          now={now}
          checkedIn={attendances.some((item) => item.registration.event.id === nextUp.id)}
          onOpenCheckIn={setCheckInEvent}
        />
      )}

      <section aria-labelledby="my-clubs-heading" className="space-y-2">
        <h2 id="my-clubs-heading" className="text-heading text-text">
          Clubs
        </h2>
        {isLoading ? (
          <Skeleton className="h-14 w-full rounded-card" />
        ) : memberships.length > 0 ? (
          <ul>
            {memberships.map((membership) => (
              <ListRow
                key={membership.id}
                title={membership.organization.name}
                to={`${base}/clubs/${membership.organization.slug}`}
                meta={[
                  membership.role === "officer" ? membership.officer_title || "Officer" : "Member",
                  ...(membership.joined_on
                    ? [`Since ${formatRecordDay(membership.joined_on)}`]
                    : []),
                ]}
                status={
                  membership.state === "pending" ? <StatusBadge status="request_pending" /> : null
                }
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
            title="You haven't joined any clubs yet."
            description="Browse clubs to find one."
            action={
              <Link to={`${base}/clubs`} className={linkButton}>
                Browse clubs
              </Link>
            }
          />
        )}
      </section>

      <section aria-labelledby="attendance-heading" className="space-y-2">
        <h2 id="attendance-heading" className="text-heading text-text">
          Attendance
        </h2>
        {isLoading ? (
          <Skeleton className="h-14 w-full rounded-card" />
        ) : attendances.length > 0 ? (
          <ul>
            {attendances.map((attendance) => {
              const event = attendance.registration.event;
              return (
                <ListRow
                  key={attendance.id}
                  title={event.title}
                  to={`${base}/events/${event.id}`}
                  meta={[
                    shortDate(attendance.checked_in_at),
                    event.organization?.name ?? event.location,
                  ]}
                  status={<StatusBadge status={attendanceStatusKind(attendance.source)} />}
                />
              );
            })}
          </ul>
        ) : (
          <EmptyState
            title="No attendance recorded."
            description="Check in at an event with the code the officer shows."
          />
        )}
        {removedCheckIns.length > 0 && (
          <ul>
            {removedCheckIns.map((attendance) => (
              <RemovedCheckInRow key={attendance.id} attendance={attendance} base={base} />
            ))}
          </ul>
        )}
      </section>

      <YourCoursesSection spaces={courseSpaces} isLoading={isLoading} />

      <CalendarFeedSection />

      <CheckInModal
        event={checkInEvent}
        isOpen={Boolean(checkInEvent)}
        onClose={() => setCheckInEvent(null)}
      />
    </div>
  );
};

import { Calendar, Check, Copy, ExternalLink, RotateCw } from "lucide-react";
import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useRotateCalendarToken } from "../../hooks/useCalendarToken";
import { useEvents } from "../../hooks/useEvents";
import { useInvolvement } from "../../hooks/useInvolvement";
import { useNow } from "../../hooks/useNow";
import { copyToClipboard } from "../../lib/clipboard";
import { pickNextUp } from "../../lib/eventList";
import { pluralize } from "../../lib/utils";
import type { CampusEvent } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { ListRow } from "../common/ListRow";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";
import { CheckInModal } from "../events/CheckInModal";
import { NextUpStrip } from "../events/NextUpStrip";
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

  const [calendarToken, setCalendarToken] = useState<string | null>(null);
  const [copiedCalendar, setCopiedCalendar] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const isMountedRef = useRef(true);
  const copyTimerRef = useRef<number | null>(null);
  const rotateCalendarTokenMutation = useRotateCalendarToken();

  const clearCopyTimer = useCallback(() => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      clearCopyTimer();
    };
  }, [clearCopyTimer]);

  const handleGetCalendarToken = () => {
    rotateCalendarTokenMutation.mutate(undefined, {
      onSuccess: (res) => {
        setCalendarToken(res.token);
      },
    });
  };

  const handleCopyCalendarUrl = async (url: string) => {
    clearCopyTimer();
    setCopyFailed(false);
    const ok = await copyToClipboard(url);
    if (!isMountedRef.current) return;
    clearCopyTimer();
    if (ok) {
      setCopiedCalendar(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopiedCalendar(false);
      }, 2000);
    } else {
      setCopiedCalendar(false);
      setCopyFailed(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopyFailed(false);
      }, 4000);
    }
  };

  const heading = (
    <div>
      <h1 className="text-title text-text">My activity</h1>
      <p className="mt-1 text-body text-muted">{SUBTITLE}</p>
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

  const clubCount = memberships.length;
  const summary = `${clubCount} ${pluralize(clubCount, "club")} · ${rsvps.length} ${pluralize(
    rsvps.length,
    "RSVP",
  )} · ${attendances.length} attended`;

  const calendarPath = calendarToken ? `/api/v1/me/calendar.ics?token=${calendarToken}` : null;
  const webcalUrl =
    calendarPath && typeof window !== "undefined"
      ? `webcal://${window.location.host}${calendarPath}`
      : null;
  const httpsCalendarUrl =
    calendarPath && typeof window !== "undefined"
      ? `${window.location.origin}${calendarPath}`
      : null;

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
                  `Since ${shortDate(membership.created_at)}`,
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
                  status={<StatusBadge status="checked_in" />}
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
      </section>

      <YourCoursesSection spaces={courseSpaces} isLoading={isLoading} />

      <section aria-labelledby="calendar-heading" className="space-y-3">
        <h2 id="calendar-heading" className="text-heading text-text">
          Calendar
        </h2>
        <p className="text-body text-muted">
          Add your RSVPs to Apple Calendar, Google Calendar or Outlook.
        </p>
        {!calendarToken && (
          <Button
            variant="secondary"
            onClick={handleGetCalendarToken}
            isLoading={rotateCalendarTokenMutation.isPending}
          >
            <Calendar className="mr-1.5 size-4" aria-hidden="true" />
            <span>Subscribe to calendar</span>
          </Button>
        )}
        {httpsCalendarUrl && webcalUrl && (
          <div className="space-y-3">
            <div className="select-all truncate rounded-control border border-border bg-surface-subtle p-2.5 font-mono text-small text-text">
              {httpsCalendarUrl}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                onClick={() => void handleCopyCalendarUrl(httpsCalendarUrl)}
              >
                {copiedCalendar ? (
                  <>
                    <Check className="mr-1.5 size-4 text-success-text" aria-hidden="true" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="mr-1.5 size-4" aria-hidden="true" />
                    <span>Copy link</span>
                  </>
                )}
                <span className="sr-only"> to the calendar feed</span>
              </Button>
              <a href={webcalUrl} className={linkButton}>
                <ExternalLink className="size-4" aria-hidden="true" />
                <span>Open in calendar app</span>
              </a>
              <Button
                variant="tertiary"
                onClick={handleGetCalendarToken}
                isLoading={rotateCalendarTokenMutation.isPending}
              >
                <RotateCw className="mr-1.5 size-4" aria-hidden="true" />
                <span>Reset link</span>
                <span className="sr-only"> for the calendar feed</span>
              </Button>
            </div>
            {copyFailed && (
              <p role="alert" className="text-small text-danger-text">
                Could not copy to clipboard.
              </p>
            )}
            <p className="text-small text-muted">
              Anyone with this link can see your RSVPs. Reset it to stop the old link working.
            </p>
          </div>
        )}
      </section>

      <CheckInModal
        event={checkInEvent}
        isOpen={Boolean(checkInEvent)}
        onClose={() => setCheckInEvent(null)}
      />
    </div>
  );
};

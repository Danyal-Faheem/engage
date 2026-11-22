/**
 * Standalone Event Detail View for /events/:id and /c/:contextId/events/:id.
 *
 * Mobile: title, one fact line each for when, where, how many are going and the club, then the
 * details, with the single primary action in a sticky bottom bar. Desktop: details on the left
 * and an action card plus the officer tools on the right.
 */

import { Calendar, CalendarClock, Link2, MapPin, Users } from "lucide-react";
import type React from "react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useCancelRsvpEvent, useEvent, useRsvpEvent } from "../../hooks/useEvents";
import { useInvolvement } from "../../hooks/useInvolvement";
import { useNow } from "../../hooks/useNow";
import { copyToClipboard } from "../../lib/clipboard";
import { deriveEventRowState, type EventRowState } from "../../lib/eventList";
import { formatClockTime, formatEventDayHeading, formatEventTimeRange } from "../../lib/eventTime";
import { eventCategoryLabel } from "../../lib/labels";
import type { CampusEvent } from "../../types";
import { Button } from "../common/Button";
import { EmptyState } from "../common/EmptyState";
import { OrganizationLogo } from "../common/OrganizationLogo";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";
import { StickyActionBar } from "../common/StickyActionBar";
import { Breadcrumbs } from "../shell/Breadcrumbs";
import { CheckInModal } from "./CheckInModal";
import { EventOfficerTools } from "./EventOfficerTools";

/**
 * Whether the student has anything to do on this event (an action or a reason to show).
 *
 * @param state - Derived row state.
 * @returns True when the action area should render.
 */
function hasEventActions(state: EventRowState): boolean {
  return (
    state.primary !== null ||
    state.secondary !== null ||
    state.checkInDisabledUntil !== null ||
    state.full
  );
}

/** Props for {@link EventActions}. */
interface EventActionsProps {
  event: CampusEvent;
  state: EventRowState;
  onCheckIn: () => void;
  onRsvp: () => void;
  onCancelRsvp: () => void;
  isRsvpPending: boolean;
  isCancelPending: boolean;
  hasError: boolean;
}

/**
 * The student's actions for the event: one primary (RSVP or Check in), Cancel RSVP as a quiet
 * second action, and plain reason text when the primary is unavailable. Rendered twice (sticky
 * bar and desktop card), so ids come from `useId`.
 *
 * @param props - The event, its derived state and the handlers.
 * @returns The action stack, or null when the student has nothing to do.
 */
const EventActions: React.FC<EventActionsProps> = ({
  event,
  state,
  onCheckIn,
  onRsvp,
  onCancelRsvp,
  isRsvpPending,
  isCancelPending,
  hasError,
}) => {
  const reasonId = useId();
  if (!hasEventActions(state)) return null;

  return (
    <div className="flex flex-col gap-2">
      {state.primary === "check_in" && (
        <Button size="lg" onClick={onCheckIn} className="w-full">
          Check in
        </Button>
      )}
      {state.primary === "rsvp" && (
        <Button size="lg" isLoading={isRsvpPending} onClick={onRsvp} className="w-full">
          RSVP
        </Button>
      )}
      {state.checkInDisabledUntil && (
        <>
          <Button
            size="lg"
            variant="outline"
            disabled
            aria-describedby={reasonId}
            className="w-full"
          >
            Check in
          </Button>
          <p id={reasonId} className="text-small text-muted">
            Check-in opens {formatClockTime(state.checkInDisabledUntil, event.timezone)}
          </p>
        </>
      )}
      {state.full && <p className="text-body text-muted">This event is full.</p>}
      {state.secondary === "check_in" && (
        <Button size="lg" variant="outline" onClick={onCheckIn} className="w-full">
          Check in
        </Button>
      )}
      {state.secondary === "cancel_rsvp" && (
        <Button variant="tertiary" isLoading={isCancelPending} onClick={onCancelRsvp}>
          Cancel RSVP
        </Button>
      )}
      {hasError && (
        <p role="alert" className="text-small text-danger-text">
          That did not go through. Try again.
        </p>
      )}
    </div>
  );
};

export const EventDetailView: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const contextId = useCourseContext() ?? undefined;
  const { user } = useAuth();
  const now = useNow();

  const [copiedShare, setCopiedShare] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const [isCheckInOpen, setIsCheckInOpen] = useState(false);
  const isMountedRef = useRef(true);
  const copyTimerRef = useRef<number | null>(null);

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

  const { data: event, isLoading, isError } = useEvent(id, contextId);
  const { data: involvement } = useInvolvement();

  const rsvpMutation = useRsvpEvent();
  const cancelRsvpMutation = useCancelRsvpEvent();

  const backPath = contextId ? `/c/${contextId}/events` : "/events";

  const handleCopyShare = async () => {
    clearCopyTimer();
    setCopyFailed(false);
    const ok = await copyToClipboard(window.location.href);
    if (!isMountedRef.current) return;
    clearCopyTimer();
    if (ok) {
      setCopiedShare(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopiedShare(false);
      }, 2000);
    } else {
      setCopiedShare(false);
      setCopyFailed(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopyFailed(false);
      }, 4000);
    }
  };

  if (isLoading) {
    return (
      <div role="status" aria-busy="true" className="mx-auto max-w-4xl space-y-4">
        <span className="sr-only">Loading event</span>
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-8 w-2/3" />
        <Skeleton className="h-5 w-1/2" />
        <Skeleton className="h-5 w-1/3" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }

  if (isError || !event) {
    return (
      <div className="mx-auto max-w-md pt-12">
        <EmptyState
          icon={<Calendar aria-hidden="true" />}
          title="Event not found"
          description="This event does not exist, or it was removed."
          action={
            <Link to={backPath}>
              <Button variant="primary">Back to events</Button>
            </Link>
          }
        />
      </div>
    );
  }

  const checkedIn = (involvement?.attendances ?? []).some(
    (attendance) => !attendance.is_voided && attendance.registration.event.id === event.id,
  );
  const state = deriveEventRowState(event, checkedIn, now);
  const isOfficerOrAdmin = Boolean(user?.is_staff || event.can_manage);
  const clubPath = contextId
    ? `/c/${contextId}/clubs/${event.organization.slug}`
    : `/clubs/${event.organization.slug}`;
  const goingText =
    event.capacity !== null
      ? `${event.active_registrations_count} of ${event.capacity} going`
      : `${event.active_registrations_count} going`;

  const actions = (
    <EventActions
      event={event}
      state={state}
      onCheckIn={() => setIsCheckInOpen(true)}
      onRsvp={() => rsvpMutation.mutate(event.id)}
      onCancelRsvp={() => cancelRsvpMutation.mutate(event.id)}
      isRsvpPending={rsvpMutation.isPending}
      isCancelPending={cancelRsvpMutation.isPending}
      hasError={rsvpMutation.isError || cancelRsvpMutation.isError}
    />
  );
  const hasActions = hasEventActions(state);

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <Breadcrumbs items={[{ label: "Events", to: backPath }, { label: event.title }]} />

      <header className="space-y-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h1 className="text-title text-text">{event.title}</h1>
          {state.status && <StatusBadge status={state.status} />}
        </div>
        <ul className="space-y-1 text-body text-text">
          <li className="flex items-start gap-2">
            <CalendarClock className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
            <span>
              {formatEventDayHeading(event.starts_at, event.timezone, now)},{" "}
              {formatEventTimeRange(event.starts_at, event.ends_at, event.timezone)}
            </span>
          </li>
          {event.location && (
            <li className="flex items-start gap-2">
              <MapPin className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
              <span>{event.location}</span>
            </li>
          )}
          <li className="flex items-start gap-2">
            <Users className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
            <span>{goingText}</span>
          </li>
          <li>
            <Link
              to={clubPath}
              className="inline-flex min-h-11 items-center gap-2 text-link hover:underline"
            >
              <OrganizationLogo
                name={event.organization.name}
                logoUrl={event.organization.logo_url}
                decorative
                className="size-5 shrink-0 rounded-badge"
                textClassName="text-caption"
              />
              {event.organization.name}
            </Link>
          </li>
        </ul>
      </header>

      <div className="grid gap-8 pt-2 md:grid-cols-[minmax(0,1fr)_20rem]">
        <section aria-labelledby="event-details-heading" className="min-w-0 space-y-3">
          <p className="text-small text-muted">{eventCategoryLabel(event.category)}</p>
          <h2 id="event-details-heading" className="text-heading text-text">
            Details
          </h2>
          <p className="max-w-prose whitespace-pre-line text-body text-text">{event.description}</p>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="tertiary" onClick={() => void handleCopyShare()}>
              <Link2 className="size-4" aria-hidden="true" />
              <span>{copiedShare ? "Link copied" : "Copy link"}</span>
            </Button>
            <a
              href={`/api/v1/events/${event.id}/calendar.ics`}
              download={`event-${event.id}.ics`}
              className="inline-flex min-h-11 items-center gap-1.5 rounded-control px-3 text-small font-semibold text-link hover:bg-surface-subtle hover:underline"
            >
              <Calendar className="size-4" aria-hidden="true" />
              <span>Add to calendar</span>
            </a>
          </div>
          {copyFailed && (
            <p role="alert" className="text-small text-danger-text">
              Could not copy to clipboard.
            </p>
          )}
        </section>

        <aside className="min-w-0 space-y-4 md:order-last">
          {hasActions && (
            <div className="hidden rounded-card border border-border p-4 md:block">{actions}</div>
          )}
          {isOfficerOrAdmin && <EventOfficerTools event={event} />}
        </aside>
      </div>

      {hasActions && <StickyActionBar>{actions}</StickyActionBar>}

      <CheckInModal event={event} isOpen={isCheckInOpen} onClose={() => setIsCheckInOpen(false)} />
    </div>
  );
};

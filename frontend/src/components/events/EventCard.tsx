import { Check, Copy, Users } from "lucide-react";
import type React from "react";
import { useId } from "react";
import { Link } from "react-router-dom";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useCopyFeedback } from "../../hooks/useCopyFeedback";
import { useCancelRsvpMutation, useRsvpMutation } from "../../hooks/useEvents";
import { deriveEventRowState } from "../../lib/eventList";
import { formatClockTime, formatEventTimeRange } from "../../lib/eventTime";
import { eventToneKey } from "../../lib/tone";
import type { CampusEvent, RecordSource } from "../../types";
import { Button, buttonClasses } from "../common/Button";
import { CoverImage } from "../common/CoverImage";
import { ListRow } from "../common/ListRow";
import { StatusBadge } from "../common/StatusBadge";
import { eventCategoryIcon } from "./categoryIcon";

/** Props for {@link EventCard}. */
export interface EventCardProps {
  event: CampusEvent;
  /** Opens the check-in dialog for this event. */
  onOpenCheckIn: (event: CampusEvent) => void;
  /** Opens the officer roster dialog for this event. */
  onOpenOfficerRoster: (event: CampusEvent) => void;
  /** Where the student's attendance of this event was recorded, or null without one. */
  attendance?: RecordSource | null;
  /** Reference instant for the check-in window and ended state; refreshed by the caller. */
  now?: Date;
}

/**
 * Event list row: a small picture (the event's cover, or its category icon on a tone when there is
 * none), title, "6:00–8:00 PM UTC · place", a status label or the going count, and at most one
 * filled action (RSVP, or Check in once the window opens). A registered student whose window has
 * not opened sees a disabled Check in with the reason beside it. Officers also get their PIN and a
 * Roster shortcut under the row.
 *
 * Render inside a `ul`.
 *
 * @param props - The event and the student's attendance.
 * @returns A list row.
 */
export const EventCard: React.FC<EventCardProps> = ({
  event,
  onOpenCheckIn,
  onOpenOfficerRoster,
  attendance = null,
  now,
}) => {
  const { user } = useAuth();
  const contextId = useCourseContext() ?? undefined;
  const { copied, copyFailed, copy } = useCopyFeedback();
  const rsvpMutation = useRsvpMutation();
  const cancelRsvpMutation = useCancelRsvpMutation();
  const reasonId = useId();

  const state = deriveEventRowState(event, attendance, now ?? new Date());
  const isOfficerOrAdmin = Boolean(user?.is_staff || event.can_manage);
  const targetPath = contextId ? `/c/${contextId}/events/${event.id}` : `/events/${event.id}`;

  const handleCopyPin = async () => {
    if (!event.checkin_pin) return;
    await copy(event.checkin_pin);
  };

  const checkInButton = (variant: "primary" | "outline", disabled = false) => (
    <Button
      size={variant === "primary" ? "lg" : "md"}
      variant={variant}
      disabled={disabled}
      aria-describedby={disabled ? reasonId : undefined}
      onClick={() => onOpenCheckIn(event)}
    >
      <span>Check in</span>
      <span className="sr-only"> for {event.title}</span>
    </Button>
  );

  const actions = (
    <div className="flex flex-col items-end gap-1">
      <div className="flex flex-wrap items-center justify-end gap-2">
        {state.secondary === "cancel_rsvp" && (
          <Button
            variant="tertiary"
            isLoading={cancelRsvpMutation.isPending}
            onClick={() => cancelRsvpMutation.mutate(event.id)}
          >
            <span>Cancel RSVP</span>
            <span className="sr-only"> for {event.title}</span>
          </Button>
        )}
        {state.secondary === "check_in" && checkInButton("outline")}
        {state.primary === "check_in" && checkInButton("primary")}
        {state.checkInDisabledUntil && checkInButton("outline", true)}
        {state.primary === "rsvp" &&
          (event.has_questions ? (
            // Questions come first, so the card opens the event page instead of registering in one tap.
            <Link to={targetPath} className={buttonClasses("primary", "lg")}>
              <span>Answer and RSVP</span>
              <span className="sr-only"> to attend {event.title}</span>
            </Link>
          ) : (
            <Button
              size="lg"
              isLoading={rsvpMutation.isPending}
              onClick={() => rsvpMutation.mutate({ eventId: event.id })}
            >
              <span>RSVP</span>
              <span className="sr-only"> to attend {event.title}</span>
            </Button>
          ))}
      </div>
      {state.checkInDisabledUntil && (
        <p id={reasonId} className="text-small text-muted">
          Check-in opens {formatClockTime(state.checkInDisabledUntil, event.timezone)}
        </p>
      )}
      {state.full && <p className="text-small text-muted">This event is full.</p>}
      {(rsvpMutation.isError || cancelRsvpMutation.isError) && (
        <p role="alert" className="text-small text-danger-text">
          That did not go through. Try again.
        </p>
      )}
    </div>
  );

  const hasActions =
    state.primary !== null ||
    state.secondary !== null ||
    state.checkInDisabledUntil !== null ||
    state.full;

  // The second meta line keeps to two items: the place, with "Free food" after it when there is food.
  const placeLine = [event.location, event.free_food ? "Free food" : ""]
    .filter(Boolean)
    .join(" · ");

  return (
    <ListRow
      to={targetPath}
      title={event.title}
      leading={
        <CoverImage
          src={event.cover_url}
          alt=""
          toneKey={eventToneKey(event)}
          icon={eventCategoryIcon(event.category)}
          iconClassName="size-6"
          className="size-12 rounded-control border border-border"
        />
      }
      meta={[
        formatEventTimeRange(event.starts_at, event.ends_at, event.timezone),
        ...(placeLine ? [placeLine] : []),
      ]}
      status={
        state.status ? (
          <StatusBadge status={state.status} />
        ) : state.goingLabel ? (
          <span className="text-small text-muted tabular-nums">{state.goingLabel}</span>
        ) : undefined
      }
      action={hasActions ? actions : undefined}
      footer={
        isOfficerOrAdmin ? (
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2 rounded-control bg-surface-subtle px-3 py-2 text-small">
              <span className="font-semibold text-text">Event PIN</span>
              <span className="font-mono font-semibold tracking-widest text-text">
                {event.checkin_pin ?? "----"}
              </span>
              <Button
                size="sm"
                variant="tertiary"
                onClick={() => void handleCopyPin()}
                className="ml-auto"
              >
                {copied ? (
                  <>
                    <Check className="size-4" aria-hidden="true" />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="size-4" aria-hidden="true" />
                    <span>Copy PIN</span>
                  </>
                )}
              </Button>
              <Button size="sm" variant="tertiary" onClick={() => onOpenOfficerRoster(event)}>
                <Users className="size-4" aria-hidden="true" />
                <span>Roster</span>
              </Button>
            </div>
            {copyFailed && (
              <p role="alert" className="text-small text-danger-text">
                Could not copy to clipboard.
              </p>
            )}
          </div>
        ) : undefined
      }
    />
  );
};

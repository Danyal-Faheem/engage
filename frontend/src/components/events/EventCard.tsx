import { Check, Copy, Users } from "lucide-react";
import type React from "react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useCourseContext } from "../../context/CourseContext";
import { useAuth } from "../../hooks/useAuth";
import { useCancelRsvpMutation, useRsvpMutation } from "../../hooks/useEvents";
import { copyToClipboard } from "../../lib/clipboard";
import { deriveEventRowState } from "../../lib/eventList";
import { formatClockTime, formatEventTimeRange } from "../../lib/eventTime";
import type { CampusEvent } from "../../types";
import { Button } from "../common/Button";
import { ListRow } from "../common/ListRow";
import { StatusBadge } from "../common/StatusBadge";

/** Props for {@link EventCard}. */
export interface EventCardProps {
  event: CampusEvent;
  /** Opens the check-in dialog for this event. */
  onOpenCheckIn: (event: CampusEvent) => void;
  /** Opens the officer roster dialog for this event. */
  onOpenOfficerRoster: (event: CampusEvent) => void;
  /** True when the student has a non-voided attendance for this event. */
  checkedIn?: boolean;
  /** Reference instant for the check-in window and ended state; refreshed by the caller. */
  now?: Date;
}

/**
 * Event list row: title, "6:00–8:00 PM UTC · place", a status label or the going count, and at
 * most one filled action (RSVP, or Check in once the window opens). A registered student whose
 * window has not opened sees a disabled Check in with the reason beside it. Officers also get
 * their PIN and a Roster shortcut under the row.
 *
 * Render inside a `ul`.
 *
 * @param props - The event and the student's check-in state.
 * @returns A list row.
 */
export const EventCard: React.FC<EventCardProps> = ({
  event,
  onOpenCheckIn,
  onOpenOfficerRoster,
  checkedIn = false,
  now,
}) => {
  const { user } = useAuth();
  const contextId = useCourseContext() ?? undefined;
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const isMountedRef = useRef(true);
  const copyTimerRef = useRef<number | null>(null);
  const rsvpMutation = useRsvpMutation();
  const cancelRsvpMutation = useCancelRsvpMutation();
  const reasonId = useId();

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

  const state = deriveEventRowState(event, checkedIn, now ?? new Date());
  const isOfficerOrAdmin = Boolean(user?.is_staff || event.can_manage);
  const targetPath = contextId ? `/c/${contextId}/events/${event.id}` : `/events/${event.id}`;

  const handleCopyPin = async () => {
    if (!event.checkin_pin) return;
    clearCopyTimer();
    setCopyFailed(false);
    const ok = await copyToClipboard(event.checkin_pin);
    if (!isMountedRef.current) return;
    clearCopyTimer();
    if (ok) {
      setCopied(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopied(false);
      }, 2000);
    } else {
      setCopied(false);
      setCopyFailed(true);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopyFailed(false);
      }, 4000);
    }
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
        {state.primary === "rsvp" && (
          <Button
            size="lg"
            isLoading={rsvpMutation.isPending}
            onClick={() => rsvpMutation.mutate(event.id)}
          >
            <span>RSVP</span>
            <span className="sr-only"> to attend {event.title}</span>
          </Button>
        )}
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

  return (
    <ListRow
      to={targetPath}
      title={event.title}
      meta={[
        formatEventTimeRange(event.starts_at, event.ends_at, event.timezone),
        ...(event.location ? [event.location] : []),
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

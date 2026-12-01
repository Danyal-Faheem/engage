import type React from "react";
import { Link } from "react-router-dom";
import { canCheckInFromNextUp } from "../../lib/eventList";
import { formatEventSchedule } from "../../lib/eventTime";
import type { CampusEvent } from "../../types";
import { Button } from "../common/Button";
import { StatusBadge } from "../common/StatusBadge";

/** Props for {@link NextUpStrip}. */
export interface NextUpStripProps {
  /** The student's soonest upcoming RSVP. */
  event: CampusEvent;
  /** Route of the event's detail page. */
  to: string;
  /** Reference instant for the check-in window and the Today/Tomorrow label. */
  now: Date;
  /** True when the student has already checked in to this event. */
  checkedIn: boolean;
  /** Opens the check-in dialog for this event. */
  onOpenCheckIn: (event: CampusEvent) => void;
}

/**
 * "Next up" strip above the events list: the student's soonest RSVP with its schedule and, when
 * the check-in window is open and the student has not checked in yet, a quiet Check in button
 * (the filled action stays on the row below). The link text is one run, so the title does not appear twice as separate text.
 *
 * @param props - The event, its route and the check-in handler.
 * @returns A tinted section.
 */
export const NextUpStrip: React.FC<NextUpStripProps> = ({
  event,
  to,
  now,
  checkedIn,
  onOpenCheckIn,
}) => {
  const offerCheckIn = canCheckInFromNextUp(event, checkedIn, now);
  return (
    <section
      aria-labelledby="next-up-heading"
      className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-card bg-surface-tint px-4 py-3"
    >
      <div className="min-w-0 flex-1 basis-48">
        <h2 id="next-up-heading" className="text-small font-semibold text-text">
          Next up
        </h2>
        <Link to={to} className="text-subheading text-link hover:underline">
          {event.title}
          <span className="sr-only">, </span>
          <span className="block text-small font-normal text-text">
            {formatEventSchedule(event.starts_at, event.ends_at, event.timezone, now)}
          </span>
        </Link>
      </div>
      <StatusBadge status={checkedIn ? "checked_in" : "going"} />
      {offerCheckIn && (
        <Button variant="secondary" onClick={() => onOpenCheckIn(event)}>
          <span>Check in</span>
          <span className="sr-only"> for {event.title}</span>
        </Button>
      )}
    </section>
  );
};

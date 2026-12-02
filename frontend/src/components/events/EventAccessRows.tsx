/**
 * How an event is reached and set up for access, on its page: the join link for people who RSVP'd,
 * a note that the link comes after an RSVP, whether food is provided, and the accessibility notes
 * under the details.
 */

import { Utensils, Video } from "lucide-react";
import type React from "react";
import { safeHttpUrl } from "../../lib/url";
import type { CampusEvent } from "../../types";

/** Props for {@link EventAccessRows}. */
export interface EventAccessRowsProps {
  /** The event as the viewer sees it. The join link is present only for people who may see it. */
  event: CampusEvent;
}

/**
 * The rows of an event's header list that say how to take part: the join link, and whether food is
 * provided. Renders list items, so it goes inside the `ul`.
 *
 * @param props - The event being shown.
 * @returns The join link for a registered viewer or a manager, a note for everyone else with a
 *   link, and a row for free food. Nothing for an event with none of these.
 */
export const EventAccessRows: React.FC<EventAccessRowsProps> = ({ event }) => {
  const joinUrl = event.online_url ? safeHttpUrl(event.online_url) : null;
  return (
    <>
      {joinUrl && (
        <li className="flex items-start gap-2">
          <Video className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
          <span className="flex min-w-0 flex-col">
            <a
              href={joinUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-h-11 items-center text-link hover:underline"
            >
              Join online
              <span className="sr-only"> (opens in a new tab)</span>
            </a>
            {event.can_manage && (
              <span className="text-small text-muted">Only people who RSVP see this link.</span>
            )}
          </span>
        </li>
      )}
      {!joinUrl && event.has_online_link && (
        <li className="flex items-start gap-2">
          <Video className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
          <span>Online link shared after you RSVP</span>
        </li>
      )}
      {event.free_food && (
        <li className="flex items-start gap-2">
          <Utensils className="mt-0.5 size-5 shrink-0 text-muted" aria-hidden="true" />
          <span>Free food</span>
        </li>
      )}
    </>
  );
};

/** Props for {@link EventAccessibility}. */
export interface EventAccessibilityProps {
  /** The accessibility notes the officers wrote. Blank notes show nothing. */
  notes?: string;
}

/**
 * The accessibility notes, under an event's details. They are shown only when they are filled.
 *
 * @param props - The notes to show.
 * @returns A heading and the notes, or nothing when there are none.
 */
export const EventAccessibility: React.FC<EventAccessibilityProps> = ({ notes }) => {
  if (!notes?.trim()) return null;
  return (
    <div className="space-y-2">
      <h2 id="event-accessibility-heading" className="text-heading text-text">
        Accessibility
      </h2>
      <p className="max-w-prose whitespace-pre-line text-body text-text">{notes}</p>
    </div>
  );
};

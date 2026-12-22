/**
 * What a student who attended an event sees at its address once the event is no longer open to
 * them, for example after it was limited to members. They can still rate it.
 */

import type React from "react";
import { useEventFeedback } from "../../hooks/useEventFeedback";
import { formatEventDayHeading } from "../../lib/eventTime";
import type { CampusEvent } from "../../types";
import { Skeleton } from "../common/Skeleton";
import { EventFeedbackPrompt } from "./EventFeedbackPrompt";

/** Props for {@link HiddenEventPage}. */
export interface HiddenEventPageProps {
  /** The event, as the student's own check-in describes it. */
  event: CampusEvent;
  /** Shown instead when there is nothing for this student to rate or read here. */
  notFound: React.ReactElement;
}

/**
 * The event's name and date with the feedback form, and nothing else about the event. The server
 * decides who may rate, so anyone else sees the usual "Event not found".
 *
 * @param props - The attended event and the page to fall back to.
 * @returns The page body.
 */
export function HiddenEventPage({ event, notFound }: HiddenEventPageProps): React.JSX.Element {
  const { data, isLoading } = useEventFeedback(event.id);
  if (isLoading) return <Skeleton className="mx-auto h-32 w-full max-w-md" />;
  if (!data || (!data.can_give && data.rating === null)) return notFound;
  return (
    <div className="mx-auto max-w-md space-y-6">
      <div className="space-y-1">
        <h1 className="text-title text-text">{event.title}</h1>
        <p className="text-body text-muted">
          {formatEventDayHeading(event.starts_at, event.timezone)} · {event.organization.name}
        </p>
      </div>
      <p className="text-body text-text">
        This event's page is no longer open to you. You checked in, so your rating still counts.
      </p>
      <EventFeedbackPrompt eventId={event.id} timeZone={event.timezone} />
    </div>
  );
}

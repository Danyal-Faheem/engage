/**
 * "Happening soon" on the Clubs home: the next week's published events as a row of cards with their
 * pictures, so a student can see what is on and tap straight into one.
 */

import type React from "react";
import { useId } from "react";
import { Link } from "react-router-dom";
import { useEvents } from "../../hooks/useEvents";
import { useNow } from "../../hooks/useNow";
import { formatEventSchedule } from "../../lib/eventTime";
import { pickHappeningSoon } from "../../lib/happeningSoon";
import { eventToneKey } from "../../lib/tone";
import type { CampusEvent } from "../../types";
import { CoverImage } from "../common/CoverImage";
import { Skeleton } from "../common/Skeleton";
import { StatusBadge } from "../common/StatusBadge";
import { eventCategoryIcon } from "./categoryIcon";

const SKELETON_SLOTS = ["hs-1", "hs-2", "hs-3"];

/** Props for {@link HappeningSoonCard}. */
interface HappeningSoonCardProps {
  /** The event to show. */
  event: CampusEvent;
  /** Reference instant for the schedule wording ("Today", "Tomorrow"). */
  now: Date;
}

/**
 * One card in the rail: the event's picture, title, when, club and, when the student is going, a
 * status badge. The whole card is one link to the event page.
 *
 * @param props - The event and the reference instant.
 * @returns A list item holding the card link.
 */
const HappeningSoonCard: React.FC<HappeningSoonCardProps> = ({ event, now }) => (
  <li className="w-64 shrink-0 snap-start">
    <Link
      to={`/events/${event.id}`}
      className="group flex h-full flex-col gap-2 rounded-control pointer-coarse:active:scale-[0.98]"
    >
      <CoverImage
        src={event.cover_url}
        alt=""
        toneKey={eventToneKey(event)}
        icon={eventCategoryIcon(event.category)}
        className="aspect-video w-full rounded-control border border-border"
      />
      <span className="line-clamp-2 text-subheading text-text group-hover:underline">
        {event.title}
      </span>
      <span className="text-small text-muted">
        {formatEventSchedule(event.starts_at, event.ends_at, event.timezone, now)}
      </span>
      <span className="text-small text-muted">{event.organization.name}</span>
      {event.is_registered && (
        <span className="self-start">
          <StatusBadge status="going" />
        </span>
      )}
    </Link>
  </li>
);

/**
 * The "Happening soon" rail. It shows three skeleton cards while loading, and nothing at all when
 * the request fails or no event is coming up, so an empty week leaves the Clubs home unchanged.
 *
 * @returns The labelled section of event cards, or null.
 */
export const HappeningSoon: React.FC = () => {
  const headingId = useId();
  const now = useNow();
  const { data, isLoading, isError } = useEvents({ tab: "upcoming", thisWeek: true });

  const header = (
    <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
      <h2 id={headingId} className="text-heading text-text">
        Happening soon
      </h2>
      <Link
        to="/events"
        className="inline-flex min-h-11 items-center text-small font-semibold text-link underline-offset-4 hover:underline"
      >
        See all events
      </Link>
    </div>
  );

  if (isLoading) {
    return (
      <section aria-labelledby={headingId} className="space-y-3">
        {header}
        <div role="status" aria-busy="true" className="flex gap-3 overflow-hidden">
          <span className="sr-only">Loading events</span>
          {SKELETON_SLOTS.map((slot) => (
            <div key={slot} className="w-64 shrink-0 space-y-2">
              <Skeleton className="aspect-video w-full rounded-control" />
              <Skeleton className="h-5 w-4/5" />
              <Skeleton className="h-4 w-3/5" />
            </div>
          ))}
        </div>
      </section>
    );
  }

  const events = pickHappeningSoon(data?.pages.flatMap((page) => page.results) ?? [], now);
  if (isError || events.length === 0) return null;

  return (
    <section aria-labelledby={headingId} className="space-y-3">
      {header}
      <ul aria-label="Happening soon" className="flex snap-x snap-mandatory gap-3 overflow-x-auto">
        {events.map((event) => (
          <HappeningSoonCard key={event.id} event={event} now={now} />
        ))}
      </ul>
    </section>
  );
};

/**
 * Pure helper for the "Happening soon" rail on the Clubs home: which events it shows, and in what
 * order.
 */

import type { CampusEvent } from "../types";

/** The most cards the rail shows. */
export const HAPPENING_SOON_LIMIT = 6;

/**
 * Picks the published events that have not ended, soonest first. An event still running counts as
 * not ended. Drafts and cancelled events never appear.
 *
 * @param events - Events from the upcoming list, in any order. The array is not changed.
 * @param now - Reference instant.
 * @param limit - The most events to return.
 * @returns Up to `limit` events, earliest start first.
 */
export function pickHappeningSoon(
  events: CampusEvent[],
  now: Date = new Date(),
  limit = HAPPENING_SOON_LIMIT,
): CampusEvent[] {
  return events
    .filter(
      (event) => event.status === "published" && new Date(event.ends_at).getTime() >= now.getTime(),
    )
    .sort((a, b) => new Date(a.starts_at).getTime() - new Date(b.starts_at).getTime())
    .slice(0, limit);
}

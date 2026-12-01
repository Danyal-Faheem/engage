/**
 * Pure helpers for the student events filters: the query string the events list sends, and the
 * "This week" date range.
 */

/** The filters a student can set on the events list, besides the tab and the category. */
export interface EventDiscoveryFilters {
  /** Text typed in the search box. Blank means no search. */
  q?: string;
  /** "This week": events starting from today for the next seven days. */
  thisWeek?: boolean;
  /** Only events of clubs the student follows. */
  following?: boolean;
  /** Only events the student marked interested. */
  interested?: boolean;
}

/** The start and end instants of a half-open range, as ISO 8601 strings with a UTC offset. */
export interface InstantRange {
  /** Inclusive start, local midnight today. */
  from: string;
  /** Exclusive end, local midnight seven days later. */
  to: string;
}

/** Days covered by "This week", counting today. */
const THIS_WEEK_DAYS = 7;

/**
 * The seven days from today, read in the browser's own time zone, so "today" is the student's
 * day. The bounds are sent as instants, so the server does not need to know the browser's zone.
 *
 * @param now - Reference instant.
 * @returns Local midnight today and local midnight seven days later.
 */
export function thisWeekRange(now: Date = new Date()): InstantRange {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const endOfWeek = new Date(
    startOfToday.getFullYear(),
    startOfToday.getMonth(),
    startOfToday.getDate() + THIS_WEEK_DAYS,
  );
  return { from: startOfToday.toISOString(), to: endOfWeek.toISOString() };
}

/**
 * Turns the student's events filters into the query parameters the events endpoint reads. A
 * filter that is off adds no parameter, so the default request stays the same as before.
 *
 * @param filters - The filters the student has set.
 * @param now - Reference instant for "This week".
 * @returns The parameters to add to the events list request.
 */
export function eventDiscoveryParams(
  filters: EventDiscoveryFilters,
  now: Date = new Date(),
): URLSearchParams {
  const params = new URLSearchParams();
  const q = filters.q?.trim();
  if (q) params.set("q", q);
  if (filters.thisWeek) {
    const range = thisWeekRange(now);
    params.set("from", range.from);
    params.set("to", range.to);
  }
  if (filters.following) params.set("following", "1");
  if (filters.interested) params.set("interested", "1");
  return params;
}

/**
 * Whether any discovery filter narrows the list, so an empty result can say the filters matched
 * nothing rather than that there are no events at all.
 *
 * @param filters - The filters the student has set.
 * @returns True when at least one filter or a non-blank search is set.
 */
export function hasDiscoveryFilters(filters: EventDiscoveryFilters): boolean {
  return Boolean(filters.q?.trim() || filters.thisWeek || filters.following || filters.interested);
}

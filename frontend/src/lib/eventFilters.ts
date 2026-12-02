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
  /** Only events that provide food. */
  freeFood?: boolean;
}

/** The start and end instants of a half-open range, as ISO 8601 strings with a UTC offset. */
export interface InstantRange {
  /** Inclusive start, local midnight today. */
  from: string;
  /** Exclusive end, local midnight seven days later. */
  to: string;
}

/**
 * The events list query as the endpoint reads it. A filter that is off is absent, so the object
 * can be spread straight into a query key: the cache then holds one list per set of bounds.
 */
export interface EventDiscoveryQuery {
  /** Search text, trimmed. Absent when blank. */
  q?: string;
  /** Inclusive start of "This week", as an ISO 8601 instant with a UTC offset. */
  from?: string;
  /** Exclusive end of "This week", as an ISO 8601 instant with a UTC offset. */
  to?: string;
  /** Present and true only when the student limits the list to clubs they follow. */
  following?: boolean;
  /** Present and true only when the student limits the list to events they marked interested. */
  interested?: boolean;
  /** Present and true only when the student limits the list to events that provide food. */
  free_food?: boolean;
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
 * Turns the student's events filters into the events list query. A filter that is off is left out,
 * so the default query stays the same as before. "This week" is read at `now`, so a caller that
 * builds the query during render gets bounds that match its query key.
 *
 * @param filters - The filters the student has set.
 * @param now - Reference instant for "This week".
 * @returns The events list query.
 */
export function eventDiscoveryQuery(
  filters: EventDiscoveryFilters,
  now: Date = new Date(),
): EventDiscoveryQuery {
  const query: EventDiscoveryQuery = {};
  const q = filters.q?.trim();
  if (q) query.q = q;
  if (filters.thisWeek) {
    const range = thisWeekRange(now);
    query.from = range.from;
    query.to = range.to;
  }
  if (filters.following) query.following = true;
  if (filters.interested) query.interested = true;
  if (filters.freeFood) query.free_food = true;
  return query;
}

/**
 * Writes the events list query as the URL parameters the endpoint reads.
 *
 * @param query - The query from `eventDiscoveryQuery`.
 * @returns The parameters to add to the events list request.
 */
export function eventDiscoveryParams(query: EventDiscoveryQuery): URLSearchParams {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.from) params.set("from", query.from);
  if (query.to) params.set("to", query.to);
  if (query.following) params.set("following", "1");
  if (query.interested) params.set("interested", "1");
  if (query.free_food) params.set("free_food", "true");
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
  return Boolean(
    filters.q?.trim() ||
      filters.thisWeek ||
      filters.following ||
      filters.interested ||
      filters.freeFood,
  );
}

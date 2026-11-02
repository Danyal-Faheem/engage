/**
 * Event time formatting in the event's own IANA timezone, not the viewer's browser zone.
 */

const DAY_MS = 86_400_000;

/**
 * Returns the event's IANA timezone when the runtime accepts it, otherwise undefined so that
 * Intl falls back to the viewer's zone instead of throwing a RangeError.
 *
 * @param timeZone - IANA zone name from the event payload (e.g. "UTC", "America/New_York").
 * @returns Canonical zone name, or undefined when missing or invalid.
 */
export function resolveTimeZone(timeZone: string | null | undefined): string | undefined {
  if (!timeZone) {
    return undefined;
  }
  try {
    return new Intl.DateTimeFormat("en-US", { timeZone }).resolvedOptions().timeZone;
  } catch {
    return undefined;
  }
}

/**
 * Whole calendar days since the epoch for the date as seen in the given zone.
 *
 * @param date - Instant to project onto a calendar day.
 * @param timeZone - Zone the calendar day is read in, or undefined for the viewer's zone.
 * @returns Integer day index; equal indexes mean the same calendar day in that zone.
 */
function calendarDayIndex(date: Date, timeZone: string | undefined): number {
  // en-CA renders YYYY-MM-DD, which parses as a UTC midnight.
  const ymd = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
  return Date.parse(`${ymd}T00:00:00Z`) / DAY_MS;
}

/**
 * Compact schedule for event cards, e.g. "Today · 2:00 PM – 4:00 PM UTC".
 * Today and Tomorrow are judged in the event's zone.
 *
 * @param startsAt - ISO 8601 start timestamp.
 * @param endsAt - ISO 8601 end timestamp.
 * @param timeZone - Event IANA timezone; invalid or missing values use the viewer's zone.
 * @param now - Reference instant for the Today/Tomorrow label.
 * @returns Human-readable schedule with the zone abbreviation on the end time.
 */
export function formatEventSchedule(
  startsAt: string,
  endsAt: string,
  timeZone?: string | null,
  now: Date = new Date(),
): string {
  const zone = resolveTimeZone(timeZone);
  const start = new Date(startsAt);
  const end = new Date(endsAt);

  const dayOffset = calendarDayIndex(start, zone) - calendarDayIndex(now, zone);
  let dayPrefix: string;
  if (dayOffset === 0) {
    dayPrefix = "Today";
  } else if (dayOffset === 1) {
    dayPrefix = "Tomorrow";
  } else {
    dayPrefix = start.toLocaleDateString("en-US", {
      weekday: "short",
      month: "short",
      day: "numeric",
      timeZone: zone,
    });
  }

  const startTime = start.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: zone,
  });
  const endTime = end.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: zone,
    timeZoneName: "short",
  });

  return `${dayPrefix} · ${startTime} – ${endTime}`;
}

/**
 * Long-form schedule for the event detail page, e.g. "Monday, November 2, 2026 • 2:00 PM – 4:00 PM UTC".
 *
 * @param startsAt - ISO 8601 start timestamp.
 * @param endsAt - ISO 8601 end timestamp.
 * @param timeZone - Event IANA timezone; invalid or missing values use the viewer's zone.
 * @returns Human-readable schedule with the zone abbreviation on the end time.
 */
export function formatEventDetailSchedule(
  startsAt: string,
  endsAt: string,
  timeZone?: string | null,
): string {
  const zone = resolveTimeZone(timeZone);
  const start = new Date(startsAt);
  const end = new Date(endsAt);

  const dayStr = start.toLocaleDateString("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
    timeZone: zone,
  });
  const startTime = start.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: zone,
  });
  const endTime = end.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: zone,
    timeZoneName: "short",
  });

  return `${dayStr} • ${startTime} – ${endTime}`;
}

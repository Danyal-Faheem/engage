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

/**
 * Zone the viewer's browser runs in, falling back to UTC when the runtime cannot report one.
 *
 * @returns IANA zone name such as "America/New_York".
 */
export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

/**
 * Every IANA zone the runtime supports, plus UTC and the viewer's zone, sorted for a select.
 *
 * @returns Unique zone names in alphabetical order.
 */
export function listTimeZones(): string[] {
  const supported =
    typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return [...new Set(["UTC", browserTimeZone(), ...supported])].sort();
}

/**
 * Milliseconds by which a zone's wall clock runs ahead of UTC at one instant.
 *
 * @param instant - Epoch milliseconds.
 * @param timeZone - IANA zone name; an unknown zone throws RangeError.
 * @returns Offset in milliseconds, negative for zones behind UTC.
 */
function zoneOffsetMs(instant: number, timeZone: string): number {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hourCycle: "h23",
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "numeric",
    minute: "numeric",
    second: "numeric",
  }).formatToParts(instant);
  const field = (type: string): number => Number(parts.find((part) => part.type === type)?.value);
  const wallAsUtc = Date.UTC(
    field("year"),
    field("month") - 1,
    field("day"),
    field("hour"),
    field("minute"),
    field("second"),
  );
  return wallAsUtc - Math.floor(instant / 1000) * 1000;
}

/**
 * Converts a wall-clock time in an IANA zone, as typed into a datetime-local input, into the
 * UTC instant the API expects. A bare datetime-local value carries no zone, so the zone's
 * offset is resolved here rather than letting `new Date()` read it in the browser's zone.
 *
 * @param wallClock - Local date and time formatted "YYYY-MM-DDTHH:mm".
 * @param timeZone - IANA zone the wall clock belongs to.
 * @returns ISO 8601 UTC timestamp, or null when the value is not in that format.
 */
export function zonedWallClockToIso(wallClock: string, timeZone: string): string | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(wallClock);
  if (!match) {
    return null;
  }
  const [year = 0, month = 0, day = 0, hour = 0, minute = 0] = match.slice(1).map(Number);
  const wallAsUtc = Date.UTC(year, month - 1, day, hour, minute);
  // Two passes: the offset at the first guess differs from the answer's offset when the guess
  // falls on the other side of a daylight-saving change.
  const firstGuess = wallAsUtc - zoneOffsetMs(wallAsUtc, timeZone);
  return new Date(wallAsUtc - zoneOffsetMs(firstGuess, timeZone)).toISOString();
}

/**
 * Formats an instant as a datetime-local value ("YYYY-MM-DDTHH:mm") read in the given zone.
 *
 * @param instant - Moment to format.
 * @param timeZone - IANA zone whose wall clock is shown.
 * @returns Value accepted by an `<input type="datetime-local">`.
 */
export function toWallClockInput(instant: Date, timeZone: string): string {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).formatToParts(instant);
  const field = (type: string): string => parts.find((part) => part.type === type)?.value ?? "";
  return `${field("year")}-${field("month")}-${field("day")}T${field("hour")}:${field("minute")}`;
}

/**
 * Time of day in the event's zone, e.g. "5:30 PM".
 *
 * @param instant - ISO 8601 timestamp.
 * @param timeZone - Event IANA timezone; invalid or missing values use the viewer's zone.
 * @returns Clock time without a zone name.
 */
export function formatClockTime(instant: string | Date, timeZone?: string | null): string {
  return new Date(instant).toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: resolveTimeZone(timeZone),
  });
}

/**
 * Time range for a list row, with the zone named once at the end. The first AM/PM is dropped
 * when both times fall on the same day and share it: "6:00–8:00 PM UTC".
 *
 * @param startsAt - ISO 8601 start timestamp.
 * @param endsAt - ISO 8601 end timestamp.
 * @param timeZone - Event IANA timezone; invalid or missing values use the viewer's zone.
 * @returns Range such as "6:00–8:00 PM UTC" or "9:26 PM–12:36 AM UTC".
 */
export function formatEventTimeRange(
  startsAt: string,
  endsAt: string,
  timeZone?: string | null,
): string {
  const zone = resolveTimeZone(timeZone);
  const start = new Date(startsAt);
  const end = new Date(endsAt);
  const startText = formatClockTime(start, zone);
  const endText = end.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone: zone,
    timeZoneName: "short",
  });
  const sameDay = calendarDayIndex(start, zone) === calendarDayIndex(end, zone);
  const startPeriod = /(AM|PM)$/i.exec(startText)?.[1];
  const endPeriod = /(AM|PM)\b/i.exec(endText)?.[1];
  const shortStart =
    sameDay && startPeriod && startPeriod === endPeriod
      ? startText.replace(/\s*(AM|PM)$/i, "")
      : startText;
  return `${shortStart}–${endText}`;
}

/**
 * Stable key for the calendar day an instant falls on in the event's zone.
 *
 * @param instant - ISO 8601 timestamp.
 * @param timeZone - Event IANA timezone; invalid or missing values use the viewer's zone.
 * @returns "YYYY-MM-DD".
 */
export function eventDayKey(instant: string, timeZone?: string | null): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: resolveTimeZone(timeZone),
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(instant));
}

/**
 * Date heading for a group of events, e.g. "Wed 4 November". The year is added only when it is
 * not the current year in that zone, so old events stay unambiguous.
 *
 * @param instant - ISO 8601 timestamp of an event in the group.
 * @param timeZone - Event IANA timezone; invalid or missing values use the viewer's zone.
 * @param now - Reference instant for the year check.
 * @returns Heading text.
 */
export function formatEventDayHeading(
  instant: string,
  timeZone?: string | null,
  now: Date = new Date(),
): string {
  const zone = resolveTimeZone(timeZone);
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    weekday: "short",
    day: "numeric",
    month: "long",
    year: "numeric",
  }).formatToParts(new Date(instant));
  const field = (type: string): string => parts.find((part) => part.type === type)?.value ?? "";
  const nowYear = new Intl.DateTimeFormat("en-US", { timeZone: zone, year: "numeric" }).format(now);
  const base = `${field("weekday")} ${field("day")} ${field("month")}`;
  return field("year") === nowYear ? base : `${base} ${field("year")}`;
}

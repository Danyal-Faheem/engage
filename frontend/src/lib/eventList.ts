/**
 * Pure helpers for the events list: date grouping and the status and actions each row shows.
 */

import { attendanceStatusKind, type StatusKind } from "../components/common/StatusBadge";
import type { Attendance, CampusEvent, RecordSource } from "../types";
import { checkInOpensAt, isCheckInOpen } from "./checkin";
import { eventDayKey, formatEventDayHeading } from "./eventTime";
import { pluralize } from "./utils";
import { isViewerRegistered, isViewerWaitlisted, showsWaitlistStatus } from "./waitlist";

/** Events that fall on one calendar day (in each event's own zone). */
export interface EventDayGroup {
  /** "YYYY-MM-DD"; unique per group. */
  key: string;
  /** Heading text such as "Wed 4 November". */
  label: string;
  events: CampusEvent[];
}

/**
 * Tells whether an event has started, so its date can no longer be cancelled from there on.
 *
 * @param startsAt - ISO 8601 event start.
 * @param now - Reference instant; injectable for tests.
 * @returns True once the start instant has been reached.
 */
export function hasEventStarted(startsAt: string, now: Date = new Date()): boolean {
  return new Date(startsAt).getTime() <= now.getTime();
}

/**
 * Groups an already ordered event list into consecutive calendar days. Order is kept, so the
 * Upcoming tab reads soonest first and the Past tab most recent first.
 *
 * @param events - Events in display order.
 * @param now - Reference instant for the heading's year check.
 * @returns One group per run of events on the same day.
 */
export function groupEventsByDay(events: CampusEvent[], now: Date = new Date()): EventDayGroup[] {
  const groups: EventDayGroup[] = [];
  for (const event of events) {
    const key = eventDayKey(event.starts_at, event.timezone);
    const last = groups[groups.length - 1];
    if (last && last.key === key) {
      last.events.push(event);
    } else {
      groups.push({
        key,
        label: formatEventDayHeading(event.starts_at, event.timezone, now),
        events: [event],
      });
    }
  }
  return groups;
}

/** Most spots left at which a capped event says so, rather than its going count. */
export const NEARLY_FULL_MAX_SPOTS = 5;

/**
 * The "1 spot left" or "3 spots left" wording for an event that is nearly full. It applies only to a
 * capped event with 1 to 5 spots left. Anything else, including a full event, returns null.
 *
 * @param capacity - The event's seat limit, or null when it has none.
 * @param spotsLeft - Seats not yet taken, from the API; absent or null when there is no limit.
 * @returns The label, or null when the event is not nearly full.
 */
export function spotsLeftText(
  capacity: number | null,
  spotsLeft: number | null | undefined,
): string | null {
  if (capacity === null || typeof spotsLeft !== "number") return null;
  if (spotsLeft < 1 || spotsLeft > NEARLY_FULL_MAX_SPOTS) return null;
  return `${spotsLeft} ${pluralize(spotsLeft, "spot")} left`;
}

/** What a list row shows for one event and the signed-in student. */
export interface EventRowState {
  /** Status label, or null when none applies. */
  status: StatusKind | null;
  /** "12 of 40 going" style count; only set when there is no status label. */
  goingLabel: string | null;
  /** The single filled action, or null. */
  primary: "check_in" | "rsvp" | null;
  /** A quieter second action: walk-in check-in for an unregistered student, or cancelling. */
  secondary: "check_in" | "cancel_rsvp" | null;
  /** When set, a disabled Check in is shown with "Check-in opens <time>"; this is that instant. */
  checkInDisabledUntil: Date | null;
  /**
   * The event is at capacity and the student is not registered: explain instead of RSVP. Never
   * set for a waitlisted event; the event page carries the waitlist action.
   */
  full: boolean;
}

/**
 * Says for each event the student attended where that was recorded. Voided check-ins do not count.
 *
 * @param attendances - The student's attendance records.
 * @returns The source by event id.
 */
export function attendanceSources(attendances: readonly Attendance[]): Map<string, RecordSource> {
  return new Map(
    attendances
      .filter((attendance) => !attendance.is_voided)
      .map((attendance) => [attendance.registration.event.id, attendance.source]),
  );
}

/**
 * Derives a row's status and actions from fields the API really returns. Nothing is invented:
 * "Checked in" needs an attendance record, "Full" needs capacity and no spots left.
 *
 * @param event - Event from the list payload.
 * @param attendance - Where the student's attendance was recorded, or null without one.
 * @param now - Reference instant for ended and check-in window checks.
 * @returns The state to render.
 */
export function deriveEventRowState(
  event: CampusEvent,
  attendance: RecordSource | null,
  now: Date = new Date(),
): EventRowState {
  const registered = isViewerRegistered(event);
  const ended = new Date(event.ends_at) < now;
  const waitlisted = isViewerWaitlisted(event);
  const atCapacity = event.capacity !== null && event.spots_left === 0 && !registered;

  let status: StatusKind | null = null;
  if (event.status === "cancelled") status = "cancelled";
  else if (event.status === "draft") status = "draft";
  else if (attendance) status = attendanceStatusKind(attendance);
  else if (ended) status = "ended";
  else if (registered) status = "going";
  else if (showsWaitlistStatus(event)) status = "waitlist";
  else if (atCapacity) status = "full";

  let goingLabel: string | null = null;
  if (status === null) {
    const nearlyFull = spotsLeftText(event.capacity, event.spots_left);
    if (nearlyFull !== null) {
      goingLabel = nearlyFull;
    } else if (event.capacity !== null) {
      goingLabel = `${event.active_registrations_count} of ${event.capacity} going`;
    } else if (event.active_registrations_count > 0) {
      goingLabel = `${event.active_registrations_count} going`;
    }
  }

  const state: EventRowState = {
    status,
    goingLabel,
    primary: null,
    secondary: null,
    checkInDisabledUntil: null,
    full: false,
  };
  if (event.status !== "published" || ended) return state;

  const open = isCheckInOpen(event.starts_at, event.ends_at, now);
  if (registered) {
    if (attendance) return state;
    state.secondary = "cancel_rsvp";
    if (open) {
      state.primary = "check_in";
    } else {
      state.checkInDisabledUntil = checkInOpensAt(event.starts_at);
    }
  } else if (waitlisted || (atCapacity && event.waitlist_enabled)) {
    // Waiting, holding an offer, or full with a waitlist: the event page has the actions, so the
    // row only shows the status.
  } else if (atCapacity) {
    state.full = true;
  } else {
    state.primary = "rsvp";
    if (open) state.secondary = "check_in";
  }
  return state;
}

/**
 * The soonest upcoming event the student is registered for, for the "Next up" strip.
 *
 * @param events - Upcoming events, soonest first.
 * @param now - Reference instant.
 * @returns The event, or null when the student has no upcoming RSVP.
 */
export function pickNextUp(events: CampusEvent[], now: Date = new Date()): CampusEvent | null {
  return (
    events.find(
      (event) =>
        event.status === "published" &&
        Boolean(event.is_registered) &&
        new Date(event.ends_at) >= now,
    ) ?? null
  );
}

/**
 * Whether the "Next up" strip should offer Check in: the check-in window is open and the student has
 * not checked in yet. The row below shows "Checked in" from the same attendance records, so the strip
 * must not offer a second check-in.
 *
 * @param event - The next-up event.
 * @param checkedIn - True when the student has a non-voided attendance for this event.
 * @param now - Reference instant for the check-in window.
 * @returns True when the strip should show the Check in button.
 */
export function canCheckInFromNextUp(
  event: CampusEvent,
  checkedIn: boolean,
  now: Date = new Date(),
): boolean {
  return !checkedIn && isCheckInOpen(event.starts_at, event.ends_at, now);
}

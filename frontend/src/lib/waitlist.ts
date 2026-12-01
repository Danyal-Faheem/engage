/**
 * Pure helpers for event waitlists: the viewer's place and offer, the one waitlist action the
 * event page offers, and the waitlist fields the event form sends.
 */

import type { CampusEvent, WaitlistMode } from "../types";
import { formatClockTime, formatEventDayHeading } from "./eventTime";

/** Largest number of hours a claimable spot can be held (the API limit). */
export const MAX_OFFER_HOURS = 168;

/** Hours an offered spot is held when the form does not ask for another value. */
export const DEFAULT_OFFER_HOURS = 24;

/** Event fields that decide a viewer's waitlist state. */
export type WaitlistFields = Pick<
  CampusEvent,
  | "status"
  | "ends_at"
  | "is_registered"
  | "registration_status"
  | "waitlist_enabled"
  | "spots_left"
  | "waitlist_position"
  | "offer_expires_at"
>;

/**
 * The single waitlist action the event page shows to a viewer. `claim` is for an open offer,
 * `leave` for a waitlist place and `join` for a full event with a waitlist.
 */
export type WaitlistAction =
  | {
      kind: "claim";
      /** ISO 8601 deadline for the offer, or null when the API did not send one. */
      expiresAt: string | null;
    }
  | {
      kind: "leave";
      /** The viewer's 1-based place, or null when the API did not send one. */
      position: number | null;
    }
  | { kind: "join" };

/** The form's answer to "When the event is full". */
export type WaitlistChoice = "closed" | "auto" | "offer";

/** The waitlist fields the create and edit requests send. */
export interface WaitlistWrite {
  /** False when the event is closed or has no capacity. */
  waitlist_enabled: boolean;
  /** `offer` holds a spot for the next person; `auto` seats them directly. */
  waitlist_mode: WaitlistMode;
  /** Hours a claimable spot stays open, 1 to 168. */
  offer_hours: number;
}

/**
 * Formats a 1-based place as an English ordinal: 1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st, 101st.
 *
 * @param n - A whole number of 1 or more.
 * @returns The number with its ordinal suffix.
 * @throws RangeError when `n` is not a whole number of 1 or more.
 */
export function ordinal(n: number): string {
  if (!Number.isInteger(n) || n < 1) {
    throw new RangeError(`ordinal() needs a whole number of 1 or more, got ${n}`);
  }
  const lastTwo = n % 100;
  if (lastTwo >= 11 && lastTwo <= 13) return `${n}th`;
  switch (n % 10) {
    case 1:
      return `${n}st`;
    case 2:
      return `${n}nd`;
    case 3:
      return `${n}rd`;
    default:
      return `${n}th`;
  }
}

/**
 * Whether the viewer is waiting for a seat or holds an open offer.
 *
 * @param event - Event fields with the viewer's `registration_status`.
 * @returns True for `waitlisted` and `offered`.
 */
export function isViewerWaitlisted(event: Pick<WaitlistFields, "registration_status">): boolean {
  return event.registration_status === "waitlisted" || event.registration_status === "offered";
}

/**
 * Whether the viewer holds a seat. The API sets `is_registered` only for a seat, but the status is
 * checked too so the two fields can never disagree here.
 *
 * @param event - Event fields with the viewer's registration state.
 * @returns True when the viewer is registered.
 */
export function isViewerRegistered(
  event: Pick<WaitlistFields, "is_registered" | "registration_status">,
): boolean {
  return event.is_registered === true || event.registration_status === "registered";
}

/**
 * Whether a list row or the event header should read "Waitlist": the viewer is waiting or holds
 * an offer, or the event is full with a waitlist and the viewer has no seat.
 *
 * @param event - Event fields used for the viewer's state and capacity.
 * @returns True when the "Waitlist" status applies.
 */
export function showsWaitlistStatus(event: WaitlistFields): boolean {
  if (isViewerWaitlisted(event)) return true;
  return !isViewerRegistered(event) && event.waitlist_enabled && event.spots_left === 0;
}

/**
 * The one waitlist action the event page offers this viewer, or null when none applies and the
 * default RSVP and check-in rules decide. Priority: claim an open offer, then leave a waitlist
 * place, then join a full event with a waitlist. Nothing is offered on drafts, cancelled events or
 * events that have ended.
 *
 * @param event - Event fields that decide the viewer's state.
 * @param now - Reference instant for the ended check; injectable for tests.
 * @returns The action to show, or null.
 */
export function waitlistAction(
  event: WaitlistFields,
  now: Date = new Date(),
): WaitlistAction | null {
  if (event.status !== "published" || new Date(event.ends_at) < now) return null;
  if (event.registration_status === "offered") {
    return { kind: "claim", expiresAt: event.offer_expires_at ?? null };
  }
  if (event.registration_status === "waitlisted") {
    return { kind: "leave", position: event.waitlist_position ?? null };
  }
  if (!isViewerRegistered(event) && event.waitlist_enabled && event.spots_left === 0) {
    return { kind: "join" };
  }
  return null;
}

/**
 * Plain text for a viewer's place, for example "You're 3rd on the waitlist".
 *
 * @param position - The 1-based place, or null when the API did not send one.
 * @returns The sentence to show.
 */
export function waitlistPositionText(position: number | null): string {
  return position === null
    ? "You're on the waitlist"
    : `You're ${ordinal(position)} on the waitlist`;
}

/**
 * The offer deadline as the event's day and clock time, for example "Wed 4 November, 6:00 PM".
 * Both parts come from the event time helpers, read in the event's own zone.
 *
 * @param expiresAt - ISO 8601 deadline.
 * @param timeZone - Event IANA time zone.
 * @param now - Reference instant for the year check in the day heading.
 * @returns The deadline text.
 */
export function offerDeadlineText(
  expiresAt: string,
  timeZone: string,
  now: Date = new Date(),
): string {
  const day = formatEventDayHeading(expiresAt, timeZone, now);
  return `${day}, ${formatClockTime(expiresAt, timeZone)}`;
}

/**
 * The waitlist fields for a create or edit request, from the form's answer.
 *
 * @param choice - What the form says happens when the event is full.
 * @param hasCapacity - Whether the event has a capacity. Without one there is nothing to wait for.
 * @param offerHours - Hours to claim an offered spot; only sent for the `offer` choice.
 * @returns The three waitlist fields.
 */
export function waitlistWrite(
  choice: WaitlistChoice,
  hasCapacity: boolean,
  offerHours: number,
): WaitlistWrite {
  const enabled = hasCapacity && choice !== "closed";
  return {
    waitlist_enabled: enabled,
    waitlist_mode: choice === "offer" ? "offer" : "auto",
    offer_hours: enabled && choice === "offer" ? offerHours : DEFAULT_OFFER_HOURS,
  };
}

/**
 * Checks the form's "Hours to claim the spot" text.
 *
 * @param raw - The text as typed.
 * @returns An error message to show, or null when the hours are a whole number from 1 to 168.
 */
export function offerHoursError(raw: string): string | null {
  const trimmed = raw.trim();
  const hours = Number(trimmed);
  if (trimmed === "" || !Number.isInteger(hours) || hours < 1 || hours > MAX_OFFER_HOURS) {
    return "Enter a whole number of hours from 1 to 168.";
  }
  return null;
}

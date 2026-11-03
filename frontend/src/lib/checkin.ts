/**
 * Number of digits in an event self-check-in PIN. Mirrors CHECKIN_PIN_LENGTH in
 * service/src/engage/events/services.py; a backend test pins the server value to 6.
 */
export const CHECKIN_PIN_LENGTH = 6;

/**
 * How long before an event starts self check-in opens. Mirrors CHECKIN_OPENS_BEFORE_START in
 * service/src/engage/events/services.py (30 minutes).
 */
export const CHECKIN_OPENS_BEFORE_MS = 30 * 60 * 1000;

/**
 * When self check-in opens for an event.
 *
 * @param startsAt - ISO 8601 event start.
 * @returns The instant check-in opens (30 minutes before the start).
 */
export function checkInOpensAt(startsAt: string): Date {
  return new Date(new Date(startsAt).getTime() - CHECKIN_OPENS_BEFORE_MS);
}

/**
 * Whether the self check-in window is open: from 30 minutes before the start until the end.
 *
 * @param startsAt - ISO 8601 event start.
 * @param endsAt - ISO 8601 event end.
 * @param now - Reference instant; injectable for tests.
 * @returns True while a student can check in.
 */
export function isCheckInOpen(startsAt: string, endsAt: string, now: Date = new Date()): boolean {
  return checkInOpensAt(startsAt).getTime() <= now.getTime() && now < new Date(endsAt);
}

/**
 * Room-code helpers for QR check-in. The server owns the code: these helpers only read it from a
 * URL, format it for people, build the URL the QR encodes, and decide when the officer's screen
 * should ask for the next one. Mirrors CODE_LENGTH and CODE_WINDOW_SECONDS in
 * service/src/engage/events/checkin.py.
 */

/** Characters in a room code. */
export const CHECKIN_CODE_LENGTH = 8;

/** Seconds a room code stays current before it rotates. */
export const CHECKIN_CODE_WINDOW_SECONDS = 30;

/** Shortest gap between two requests for the next code, so a clock edge cannot make a loop. */
export const MIN_REFRESH_MS = 1_000;

/** Pause after a window boundary before asking again, so the server has already rolled over. */
const REFRESH_SLACK_MS = 250;

const CODE_PATTERN = /^[A-Z2-7]{8}$/;

/**
 * What the server says when a room code is refused. Mirrors CHECKIN_CODE_REFUSED in
 * service/src/engage/events/services.py. Shown here for a code that is malformed before any
 * request is sent. A code from the last few minutes that the server recognises gets its own
 * "expired" message, so this copy covers only the codes it cannot recognise.
 */
export const CHECKIN_CODE_REFUSED_COPY =
  "This code has expired or is not valid. Scan the screen again.";

/**
 * Reads a room code from a URL parameter, tolerating case, spaces and hyphens.
 *
 * @param raw - The raw `code` query parameter, if present.
 * @returns The canonical code, or an empty string when the value cannot be a code.
 */
export function normaliseCheckInCode(raw: string | null | undefined): string {
  if (!raw) return "";
  const text = raw.trim().toUpperCase().replace(/[\s-]/g, "");
  return CODE_PATTERN.test(text) ? text : "";
}

/**
 * Splits a room code into two halves for reading aloud and on screen.
 *
 * @param code - A canonical room code.
 * @returns The code with a space in the middle, or the input when it has the wrong length.
 */
export function formatCheckInCode(code: string): string {
  const half = CHECKIN_CODE_LENGTH / 2;
  return code.length === CHECKIN_CODE_LENGTH ? `${code.slice(0, half)} ${code.slice(half)}` : code;
}

/**
 * The URL a phone opens after scanning the officer's screen.
 *
 * @param origin - The Engage origin, such as `window.location.origin`.
 * @param eventId - Event UUID.
 * @param code - The current room code.
 * @returns The absolute check-in URL that carries the code.
 */
export function buildCheckInUrl(origin: string, eventId: string, code: string): string {
  return `${origin}/events/${encodeURIComponent(eventId)}/check-in?code=${encodeURIComponent(code)}`;
}

/**
 * When to ask the server for the next code: just after the current window ends.
 *
 * @param secondsRemaining - Seconds the server reported left in the current window.
 * @returns A delay in milliseconds, never shorter than MIN_REFRESH_MS.
 */
export function refreshDelayMs(secondsRemaining: number): number {
  return Math.max(MIN_REFRESH_MS, secondsRemaining * 1000 + REFRESH_SLACK_MS);
}

/**
 * Seconds left in the window now, counted down from the server's answer on this device's clock.
 *
 * @param secondsRemainingAtFetch - Seconds the server reported when it answered.
 * @param fetchedAtMs - Local time (ms) when that answer arrived.
 * @param nowMs - Local time (ms) now.
 * @returns Whole seconds, never negative.
 */
export function secondsLeft(
  secondsRemainingAtFetch: number,
  fetchedAtMs: number,
  nowMs: number,
): number {
  const elapsedSeconds = Math.max(0, nowMs - fetchedAtMs) / 1000;
  return Math.max(0, Math.ceil(secondsRemainingAtFetch - elapsedSeconds));
}

/**
 * How much of the countdown ring is still filled.
 *
 * @param seconds - Seconds left in the window.
 * @returns A fraction from 0 to 1.
 */
export function countdownFraction(seconds: number): number {
  return Math.min(1, Math.max(0, seconds / CHECKIN_CODE_WINDOW_SECONDS));
}

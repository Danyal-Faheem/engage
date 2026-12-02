/**
 * Pure helper for the printable event poster: the warning shown above the sheet before anyone puts
 * it up.
 */

import type { EventStatus } from "../types";

/** A warning above the poster sheet. */
export interface PosterWarning {
  /** Colour and role of the alert. */
  variant: "warning" | "danger";
  /** Plain sentence telling the officer what to do. */
  message: string;
}

/**
 * The warning a poster shows. A published event needs none. A draft or an event waiting for review
 * is not public yet, and a cancelled one is no longer on, so students who scan the code cannot open
 * the event page for it.
 *
 * @param status - The event's status.
 * @returns The warning to show, or null when the poster can go up.
 */
export function posterWarning(status: EventStatus): PosterWarning | null {
  if (status === "draft") {
    return {
      variant: "warning",
      message: "This event is a draft. Publish it before you put up posters.",
    };
  }
  if (status === "pending_review") {
    return {
      variant: "warning",
      message: "This event is waiting for review. Put up posters once it is published.",
    };
  }
  if (status === "cancelled") {
    return { variant: "danger", message: "This event is cancelled. Don't put up posters for it." };
  }
  return null;
}

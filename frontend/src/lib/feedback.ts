/**
 * Plain-language helpers for event feedback: the words for each rating, and the line officers read
 * above the results. Ratings are shown as words, never as stars or colour alone.
 */

import type { EventFeedbackSummary } from "../types";

/** A rating a student can give, from 1 (poor) to 5 (great). */
export type FeedbackRating = 1 | 2 | 3 | 4 | 5;

/** Every rating, lowest first. */
export const FEEDBACK_RATINGS: readonly FeedbackRating[] = [1, 2, 3, 4, 5];

const RATING_LABELS: Record<FeedbackRating, string> = {
  1: "Poor",
  2: "Fair",
  3: "Good",
  4: "Very good",
  5: "Great",
};

/**
 * Checks that a number from the server is a rating a student can give.
 *
 * @param value - A number from the API.
 * @returns True when the value is a whole number from 1 to 5.
 */
export function isFeedbackRating(value: number): value is FeedbackRating {
  return (FEEDBACK_RATINGS as readonly number[]).includes(value);
}

/**
 * The words for a rating.
 *
 * @param rating - A rating from 1 to 5.
 * @returns The label, such as "Very good".
 */
export function ratingLabel(rating: FeedbackRating): string {
  return RATING_LABELS[rating];
}

/**
 * The text of a rating option: its number, a middle dot and its label.
 *
 * @param rating - A rating from 1 to 5.
 * @returns For example "4 · Very good".
 */
export function ratingOptionText(rating: FeedbackRating): string {
  return `${rating} · ${ratingLabel(rating)}`;
}

/**
 * The line officers read above the feedback results. With no responses it explains the window.
 * Below the threshold it gives the count and says when results appear. From the threshold on it
 * gives the average.
 *
 * @param summary - The summary from the server.
 * @returns One sentence of plain text.
 */
export function summaryLine(summary: EventFeedbackSummary): string {
  const count = summary.response_count;
  if (count === 0) {
    return "No feedback yet. People who checked in can rate the event for 14 days after it ends.";
  }
  if (summary.average === null) {
    const noun = count === 1 ? "response" : "responses";
    return `${count} ${noun} so far. Ratings and comments show once ${summary.minimum_shown} people have answered.`;
  }
  return `Average ${summary.average.toFixed(1)} out of 5 from ${count} ${count === 1 ? "response" : "responses"}`;
}

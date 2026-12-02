import { describe, expect, it } from "vitest";
import type { EventFeedbackSummary } from "../types";
import {
  FEEDBACK_RATINGS,
  isFeedbackRating,
  ratingLabel,
  ratingOptionText,
  summaryLine,
} from "./feedback";

/**
 * A summary as the server sends it. Pass the counts; the rest follows the threshold.
 *
 * @param responseCount - Number of responses.
 * @param average - The average when results are shown, or null below the threshold.
 * @returns The summary.
 */
function summary(responseCount: number, average: number | null = null): EventFeedbackSummary {
  return {
    response_count: responseCount,
    minimum_shown: 5,
    average,
    distribution: average === null ? null : { "1": 0, "2": 0, "3": 1, "4": 2, "5": 2 },
    comments: average === null ? null : ["Great talk"],
  };
}

describe("ratingLabel", () => {
  it("gives the plain word for each rating", () => {
    expect(FEEDBACK_RATINGS.map((rating) => ratingLabel(rating))).toEqual([
      "Poor",
      "Fair",
      "Good",
      "Very good",
      "Great",
    ]);
  });
});

describe("ratingOptionText", () => {
  it("pairs the number with its word, separated by a middle dot", () => {
    expect(ratingOptionText(4)).toBe("4 · Very good");
    expect(ratingOptionText(1)).toBe("1 · Poor");
  });
});

describe("isFeedbackRating", () => {
  it("accepts only whole numbers from one to five", () => {
    expect([0, 1, 5, 6, 2.5, Number.NaN].map(isFeedbackRating)).toEqual([
      false,
      true,
      true,
      false,
      false,
      false,
    ]);
  });
});

describe("summaryLine", () => {
  it("explains the window when nobody has answered", () => {
    expect(summaryLine(summary(0))).toBe(
      "No feedback yet. People who checked in can rate the event for 14 days after it ends.",
    );
  });

  it("gives the count and says when results show, below the threshold", () => {
    expect(summaryLine(summary(1))).toBe(
      "1 response so far. Ratings and comments show once 5 people have answered.",
    );
    expect(summaryLine(summary(4))).toBe(
      "4 responses so far. Ratings and comments show once 5 people have answered.",
    );
  });

  it("gives the average and the count from the threshold on", () => {
    expect(summaryLine(summary(5, 4))).toBe("Average 4.0 out of 5 from 5 responses");
    expect(summaryLine(summary(7, 4.3))).toBe("Average 4.3 out of 5 from 7 responses");
  });
});

import { describe, expect, it } from "vitest";
import { posterWarning } from "./eventPoster";

describe("posterWarning", () => {
  it("needs no warning for a published event", () => {
    expect(posterWarning("published")).toBeNull();
  });

  it("warns about a draft, which students cannot open", () => {
    expect(posterWarning("draft")).toEqual({
      variant: "warning",
      message: "This event is a draft. Publish it before you put up posters.",
    });
  });

  it("warns about an event waiting for review, which students cannot open either", () => {
    expect(posterWarning("pending_review")).toEqual({
      variant: "warning",
      message: "This event is waiting for review. Put up posters once it is published.",
    });
  });

  it("uses the danger alert for a cancelled event", () => {
    expect(posterWarning("cancelled")).toEqual({
      variant: "danger",
      message: "This event is cancelled. Don't put up posters for it.",
    });
  });
});
